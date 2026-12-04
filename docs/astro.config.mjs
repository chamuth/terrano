// @ts-check
import { defineConfig } from "astro/config";
import starlight from "@astrojs/starlight";

// https://starlight.astro.build/reference/configuration/
export default defineConfig({
  // The public address, used for the sitemap and social cards. Change it if you add a custom domain.
  site: "https://terrano.pages.dev",
  integrations: [
    starlight({
      title: "Terrano",
      description:
        "Manual for Terrano, the procedural terrain editor for BeamNG.drive: terrain, erosion, roads, water, settlements, foliage and level export.",
      logo: { src: "./src/assets/terrano.png", alt: "Terrano" },
      favicon: "/favicon.png",
      customCss: ["./src/styles/custom.css"],
      components: { Hero: "./src/components/Hero.astro" },
      social: [
        { icon: "github", label: "GitHub", href: "https://github.com/chamuth" },
      ],
      lastUpdated: true,
      sidebar: [
        {
          label: "Start here",
          items: [
            { label: "Introduction", slug: "start/introduction" },
            { label: "Installation", slug: "start/installation" },
            { label: "Your first terrain", slug: "start/first-terrain" },
            { label: "The interface", slug: "start/interface" },
          ],
        },
        {
          label: "Concepts",
          items: [
            { label: "The node tree", slug: "concepts/node-tree" },
            { label: "Masks", slug: "concepts/masks" },
            { label: "Projects and presets", slug: "concepts/projects" },
            { label: "Performance", slug: "concepts/performance" },
          ],
        },
        {
          label: "Terrain",
          items: [{ autogenerate: { directory: "terrain" } }],
        },
        {
          label: "Ground Cover",
          items: [{ autogenerate: { directory: "ground-cover" } }],
        },
        {
          label: "Roads",
          items: [{ autogenerate: { directory: "roads" } }],
        },
        {
          label: "Export to BeamNG",
          items: [
            { label: "Create a new level", slug: "export/new-level" },
            {
              label: "Export into an existing level",
              slug: "export/existing-level",
            },
            { label: "Testing in game", slug: "export/testing" },
          ],
        },
        {
          label: "Tree Editor",
          items: [{ autogenerate: { directory: "tree-editor" } }],
        },
        {
          label: "Node reference",
          items: [{ autogenerate: { directory: "nodes" } }],
        },
        { label: "Example projects", slug: "examples" },
        { label: "Release notes", slug: "release-notes" },
        { label: "About", slug: "about" },
      ],
    }),
  ],
});
