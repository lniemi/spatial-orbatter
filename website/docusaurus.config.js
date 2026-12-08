// @ts-check
import {themes as prismThemes} from 'prism-react-renderer';

/** @type {import('@docusaurus/types').Config} */
const config = {
  title: 'Spatial Orbatter',
  tagline: 'ORBAT Mapper scenarios and NATO APP-6 symbology inside QGIS',
  favicon: 'img/logo.svg',

  future: {
    v4: true,
    faster: true,
  },

  url: 'https://lniemi.github.io',
  baseUrl: '/spatial-orbatter/',
  organizationName: 'lniemi',
  projectName: 'spatial-orbatter',
  trailingSlash: false,

  onBrokenLinks: 'throw',
  markdown: {
    hooks: {
      onBrokenMarkdownLinks: 'throw',
    },
  },

  i18n: {
    defaultLocale: 'en',
    locales: ['en'],
  },

  presets: [
    [
      'classic',
      /** @type {import('@docusaurus/preset-classic').Options} */
      ({
        docs: {
          routeBasePath: '/',
          sidebarPath: './sidebars.js',
          editUrl: 'https://github.com/lniemi/spatial-orbatter/tree/develop/website/',
          // The latest release (versions.json, frozen by scripts/prepare_release.py) is the
          // default at the site's root; the docs on develop are "Next", with Docusaurus's
          // unreleased banner.
          versions: {
            current: {label: 'Next', path: 'next'},
          },
        },
        blog: false,
        theme: {
          customCss: './src/css/custom.css',
        },
      }),
    ],
  ],

  themeConfig:
    /** @type {import('@docusaurus/preset-classic').ThemeConfig} */
    ({
      image: 'img/wordmark.png',
      colorMode: {
        respectPrefersColorScheme: true,
      },
      navbar: {
        title: 'Spatial Orbatter',
        logo: {
          alt: 'Spatial Orbatter',
          src: 'img/logo.svg',
        },
        items: [
          {to: '/installation', label: 'Install', position: 'left'},
          {to: '/editor/layout', label: 'Editor', position: 'left'},
          {to: '/remote-control', label: 'Remote control', position: 'left'},
          {to: '/development/setup', label: 'Development', position: 'left'},
          {type: 'docsVersionDropdown', position: 'right'},
          {
            href: 'https://github.com/lniemi/spatial-orbatter',
            label: 'GitHub',
            position: 'right',
          },
        ],
      },
      footer: {
        style: 'dark',
        links: [
          {
            title: 'Project',
            items: [
              {label: 'GitHub', href: 'https://github.com/lniemi/spatial-orbatter'},
              {label: 'Issues', href: 'https://github.com/lniemi/spatial-orbatter/issues'},
              {label: 'Contributing', href: 'https://github.com/lniemi/spatial-orbatter/blob/develop/CONTRIBUTING.md'},
            ],
          },
          {
            title: 'Built on',
            items: [
              {label: 'ORBAT Mapper', href: 'https://orbat-mapper.app'},
              {label: 'milsymbol', href: 'https://github.com/spatialillusions/milsymbol'},
              {label: 'QGIS', href: 'https://qgis.org'},
            ],
          },
        ],
        copyright: 'Licensed under the GNU GPL, version 2',
      },
      prism: {
        theme: prismThemes.github,
        darkTheme: prismThemes.dracula,
        additionalLanguages: ['bash', 'json', 'python', 'powershell'],
      },
    }),
};

export default config;
