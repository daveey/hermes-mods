// Disk plugins are host entry points, not a standalone browser application.
export default [{
  files: ['desktop-plugins/**/*.{js,mjs}', 'plugins/**/*.{js,mjs}'],
  languageOptions: { ecmaVersion: 'latest', sourceType: 'module' },
  rules: {
    'no-unused-vars': ['error', {
      vars: 'all', args: 'none', caughtErrors: 'none', ignoreRestSiblings: true
    }]
  }
}]
