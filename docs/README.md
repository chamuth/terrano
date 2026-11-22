# Terrano documentation

The user manual, built with [Starlight](https://starlight.astro.build) (Astro) and published on
Cloudflare Pages.

```sh
cd docs
npm install
npm run dev        # live preview at http://localhost:4321
npm run build      # static site in docs/dist/
npm run gen        # regenerate the node reference and examples page (needs Terrano's Python deps)
```

## Layout

| Path | Contents |
|---|---|
| `src/content/docs/` | The pages (Markdown / MDX). The URL follows the path. |
| `src/content/docs/nodes/` | **Generated** node reference: don't edit, run `npm run gen`. |
| `src/content/docs/examples.md` | **Generated** from `examples/README.md`. |
| `scripts/gen_nodes.py` | Builds the node pages from the entities' property schemas. Node overviews live here. |
| `scripts/property_notes.json` | One-line descriptions of node settings, shown in the reference tables. |
| `astro.config.mjs` | Site title, sidebar, social links. Add new pages to the sidebar here. |
| `src/styles/custom.css` | Accent colours. |

Re-run `npm run gen` after adding or renaming node properties or rebuilding the examples, and commit the
result: the hosted build only runs Node, not Terrano.

## Publishing (Cloudflare Pages)

Workers & Pages → Create → Pages → Connect to Git → this repository, then:

| Setting | Value |
|---|---|
| Production branch | `master` |
| Root directory | `docs` |
| Build command | `npm run build` |
| Build output directory | `dist` |

Node's version comes from `docs/.nvmrc`. Every push to `master` publishes; other branches get preview
URLs. If the project name differs from `terrano`, update `site` in `astro.config.mjs` to the real address.
