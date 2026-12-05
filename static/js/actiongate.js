// One reading action at a time. Spin, Another passage, Reveal and the first draw all change what is on screen, so they
// must never overlap; a second click while one runs is ignored, and a result that arrives after a newer view took
// over (a history entry was opened, say) is marked stale and dropped.
export function createActionGate() {
  let current = null;
  return {
    get busy() { return current !== null; },
    get active() { return current ? current.name : null; },
    /** Start an action. Returns null (do nothing) when another one is still running. */
    begin(name) {
      if (current) return null;
      const handle = { name, stale: false, finish() { if (current === handle) current = null; } };
      current = handle;
      return handle;
    },
    /** Something else took over the screen: the running action's result must not be shown. */
    invalidate() { if (current) current.stale = true; },
  };
}
