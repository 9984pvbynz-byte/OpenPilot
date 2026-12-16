// Both shells use the same offline home page with no Runtime or privileged bridge.
window.addEventListener('DOMContentLoaded', () => {
  const observer = new MutationObserver(check);
  function check() {
    if (!window.openPilot && Math.abs(window.innerWidth - 1100) <= 1 &&
        Math.abs(window.innerHeight - 760) <= 1 &&
        document.querySelector('.app-shell #goal-input') &&
        document.querySelector('[data-testid="runtime-status"][data-status="failed"]')) {
      observer.disconnect();
      document.title = 'OpenPilot:ready';
    }
  }
  observer.observe(document.body, { subtree: true, childList: true, attributes: true });
  check();
});
