// The stub of the reduck-sqlite reader when the build has no sibling checkout
// of it (vite.config.js): the SQLite backend is then off.
export const Database = {
  open() {
    throw new Error('this build has no SQLite reader (a private package of reduck-sqlite)');
  },
};
export const httpStore = () => ({});
