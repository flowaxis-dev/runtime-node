# runtime-node

Two independent parts: the packager of static sites, which FlowAxis uses for `deployment.service: static-site`, and an older dependency-free preview.

## Static sites

`tools/package_site.py` tests and builds a site, such as an Angular application, and packs the output as one ZIP. `site-publish.yml` in `flowaxis-dev/cloud-aws` and `feature.yml` in `flowaxis-dev/core` call it on a runner without credentials.

```sh
python3 tools/package_site.py examples/site site.zip --output dist/site/browser
```

It needs `package.json` with the scripts `test` and `build`, and `package-lock.json`. What it does:

1. **Checks the lockfile.** Every package must come from `https://registry.npmjs.org/` with a SHA-512. Git, file, link and workspace dependencies are refused, and so is an `.npmrc` that sets more than resolution options such as `legacy-peer-deps`.
2. **Installs with `npm ci --ignore-scripts`.** No install script runs, of the application or of a dependency. A package that only works after its `postinstall` does not work here. Angular and esbuild do not need it.
3. **Runs `npm run test` and `npm run build`** in two separate copies, each with its own install, so that a test cannot change the build. They get `CI=true` and no variable of the runner that has a token.
4. **Packs the directory of `--output`** in a fixed order, without compression or dates, so that the same files give the same SHA-256.

- `--build-env '{"PUBLIC_SITE_URL": "https://www.example.com"}'` gives variables to `npm run build`, for example for a sitemap and canonical addresses. The install and `npm run test` do not get them. Only names `PUBLIC_*`, at most 20, with up to 1,024 printable characters. They end up in files that anyone can read, so never put a secret there. Other values give another ZIP and another SHA-256. In `pipeline.yaml` the key is `aws.<environment>.static-site.build-env`.
- `ng test` needs a mode without a window. Use the Vitest builder, or Chrome headless with `--watch=false`. `CHROME_BIN` of the runner is passed on.
- File names in the output take letters, digits and `. _ ~ @ -`. Hidden files are refused, except below `.well-known/`.
- At most 5,000 files and 250 MiB.
- The build has network access, because npm needs it. The lockfile fixes what is installed, and not what the application downloads by itself while it builds.

## Node.js dependency-free build preview

A local composite action for the dependency-free Node.js example. It compiles or checks the source, runs positive and negative tests, verifies entrypoint output and returns a local SHA-256. Run only on a disposable Linux worker without credentials. The hash covers the entrypoint, not a complete release or provenance statement.

From examples/basic on a machine with the matching runtime installed run

```sh
node --test
```

The sample checks a valid greeting, blank input rejection and executable output. See [roadmap](roadmap.md) and [progress](docs/progress.md). This preview has no Core route.
