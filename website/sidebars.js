// @ts-check

/** @type {import('@docusaurus/plugin-content-docs').SidebarsConfig} */
const sidebars = {
  docs: [
    'index',
    'installation',
    'getting-started',
    {
      type: 'category',
      label: 'The editor',
      link: {type: 'doc', id: 'editor/layout'},
      items: [
        'editor/orbat',
        'editor/map',
        'editor/time',
        'editor/details',
        'editor/settings-and-shortcuts',
      ],
    },
    'scenarios',
    'remote-control',
    {
      type: 'category',
      label: 'Development',
      link: {type: 'doc', id: 'development/setup'},
      items: ['development/dev-container', 'development/extensions'],
    },
  ],
};

export default sidebars;
