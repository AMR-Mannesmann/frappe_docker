---
title: Asset Handling
---

# How assets are handled

Frappe's `sites` directory contains both persistent data (configuration and uploaded files) and build-time artifacts (`sites/assets`). Persisting built assets alongside site data can leave stale files after an image update, causing mismatches between asset files and their manifests.

Production images keep built assets outside the `sites` volume and link them into it at startup. Application code and assets then follow the same image lifecycle, while site data remains persistent. This is part of the [container immutability model](01-container-immutability.md).

## At build time

For the stock Frappe and ERPNext v16 image, the runtime copy leaves out the build tools for ERPNext Banking and Islands and for Frappe Flow and the framework Islands. Their compiled assets ship with the image. The app-root Node packages and Studio's publishing tools ship so those features can run in production.

To keep built assets tied to the deployed image, the [production](https://github.com/frappe/frappe_docker/blob/main/images/production/Containerfile) builder moves the asset tree out of `sites` before copying the bench into the runtime image. The [custom](https://github.com/frappe/frappe_docker/blob/main/images/custom/Containerfile) and [layered](https://github.com/frappe/frappe_docker/blob/main/images/layered/Containerfile) images copy the asset tree out of `sites` and remove the original directory before declaring volumes:

```dockerfile
RUN cp -r /home/frappe/frappe-bench/sites/assets /home/frappe/frappe-bench/assets && \
  rm -rf /home/frappe/frappe-bench/sites/assets
```

The final image supplies the asset tree at `/home/frappe/frappe-bench/assets`, outside the persistent `sites` volume.

This tree contains asset manifests such as `assets.json` and per-app symlinks. By default, [Frappe's asset builder](https://github.com/frappe/frappe/blob/version-16/frappe/build.py) links `sites/assets/frappe` to `/home/frappe/frappe-bench/apps/frappe/frappe/public`, and similarly for other apps with a `public` directory. The recursive copy preserves these links under `assets/`. The app's public directory, including its built `dist/` bundles, is also supplied by the image. These per-app links are separate from the `sites/assets` link created at container startup.

### Prebuilt assets for v16 images

Production, custom, and layered images with Frappe v16 check each app's GitHub
repository for the [Pilot release archive](https://github.com/frappe/pilot/blob/develop/docs/prebuilt-assets.md)
that matches its checked-out commit. The build verifies the checksum and app
manifest, then combines both asset maps from the downloads.

Apps without a usable archive build from source. When some apps use downloads,
Frappe builds the remaining apps in a single targeted build. Frappe can also
build shared outputs such as page islands for the whole bench. The build still
installs dependencies, compiles translations, and retains Studio’s publishing
tools when present.

The lookup uses the app's checkout branch. For a tagged or pinned custom app,
set `assets_branch` in its `apps.json` entry to the branch that published the
archive. For example:

```json
{
  "url": "https://github.com/example/my_app",
  "branch": "v1.4.0",
  "assets_branch": "main"
}
```

### Reuse an archive from a stock build

The stock v16 production image can also reuse an archive from an earlier build. The
archive key includes both app commits, the platform, and the Python, Node.js, and
Yarn versions. If you supply a matching archive, the build uses it first. This
also reuses the compiled translations.

To export assets, run this from the repository root with the app versions you
want to package. The export directory can live outside the build context.

```sh
docker buildx build -f images/production/Containerfile \
  --target bench-asset-export --build-arg EXPORT_BENCH_ASSETS=1 \
  --build-arg FRAPPE_BRANCH=v16.60.0 --build-arg ERPNEXT_BRANCH=v16.60.0 \
  --output type=local,dest=../bench-build-assets .
```

Pass that directory to the image build using a named context:

```sh
docker buildx build -f images/production/Containerfile \
  --build-arg FRAPPE_BRANCH=v16.60.0 --build-arg ERPNEXT_BRANCH=v16.60.0 \
  --build-context prebuilt-assets=../bench-build-assets \
  --load -t frappe/erpnext:local .
```

Keep the archive and its checksum together. Use an archive from a trusted build
because its files are served to users. If the checkout or toolchain changes and
there is no matching archive, the image tries GitHub before compiling from
source. A matching archive with a bad checksum or invalid contents fails the
build. The named context accepts archives exported by the Docker builder.

## At container startup

During container startup, the [main entrypoint](https://github.com/frappe/frappe_docker/blob/main/resources/core/main-entrypoint.sh) removes the existing `sites/assets` path, then creates a symlink from `/home/frappe/frappe-bench/sites/assets` to `/home/frappe/frappe-bench/assets` before executing the container command. A directory at `sites/assets` is removed with its contents; an existing symlink is unlinked without removing its target.

This happens at startup so it also works with pre-existing `sites` volumes. Mounting an existing volume over `sites` hides image contents at that path; a `sites/assets -> /home/frappe/frappe-bench/assets` symlink baked into the image would be hidden too. The per-app links inside this asset tree, such as `assets/frappe` pointing to the app's `public` directory, are a separate relationship. Replacing the path at startup repairs older volumes and ensures the link points to the image's assets.

If `sites/assets` is a directory, the entrypoint removes it and its contents. If it is already a symlink, only the link is removed; its target and the per-app links inside that target are left untouched. Uploaded site files belong under the site's file directories, rather than in the generated assets directory.

At runtime, the layout is as follows, with Frappe shown as an example of the per-app links:

```text
/home/frappe/frappe-bench/
|-- assets/              # Asset tree supplied by the image
|-- sites/               # Persistent sites volume
|   |-- assets -> /home/frappe/frappe-bench/assets  # Link in volume; replaced at startup
|   |-- common_site_config.json
|   `-- <site>/           # Site configuration and uploaded files
`-- logs/                # Persistence depends on the mounted volume
```

## Volume behavior

| Path                     | Storage                                                                                     | Lifecycle                                                   |
| ------------------------ | ------------------------------------------------------------------------------------------- | ----------------------------------------------------------- |
| `sites/`                 | Mounted `sites` volume                                                                      | Retained when containers are recreated with the same volume |
| `sites/assets` symlink   | Inside the `sites` volume                                                                   | Replaced by the entrypoint at startup                       |
| `assets/` symlink target | Supplied by the image                                                                       | Matches the deployed image on container recreation          |
| `logs/`                  | A named volume when explicitly mounted, otherwise an anonymous volume declared by the image | Depends on the deployment's volume management               |

Deploying an updated image by recreating the application containers has two results: the containers use the assets built into that image, and manual changes made to assets through `sites/assets` in the old containers are discarded. Site configuration and uploaded files remain in the reused `sites` volume. Building an image alone leaves running containers unchanged, and restarting the same container retains its local asset changes. See [Bind mounts and volumes](02-bind-mounts-and-volumes.md) for the repository's storage choices.

## Why runtime asset builds cause problems

Built assets are part of the immutable production application layer and must not be rebuilt at runtime. Running `bench build` inside a production container changes its local writable layer. Asset files and manifests can become inconsistent, and other services still use their own copies of the image's assets, potentially breaking the UI.

Recreating the affected containers from the intended image discards those local changes and restores the image's built assets. Restarting a container retains its writable layer and is insufficient. For intentional app changes, [build and deploy a new image](../02-setup/02-build-setup.md) so all application services use matching code and assets. Asset builds remain part of the normal [development workflow](../05-development/01-development.md).
