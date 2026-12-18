/**
 * Theme handling: 'system' follows the OS setting; 'light' / 'dark' are fixed.
 * The preference is cached in localStorage (so it applies before first paint)
 * and saved on the server (so it survives a cleared browser).
 */
const STORAGE_KEY = 'council-theme';
const media = window.matchMedia('(prefers-color-scheme: dark)');
let currentPref = localStorage.getItem(STORAGE_KEY) || 'system';

function resolve(pref) {
  return pref === 'dark' || (pref === 'system' && media.matches) ? 'dark' : 'light';
}

function paint() {
  const theme = resolve(currentPref);
  document.documentElement.dataset.theme = theme;
  const meta = document.querySelector('meta[name="theme-color"]');
  if (meta) meta.setAttribute('content', theme === 'dark' ? '#14171c' : '#f5f7fa');
}

export function applyTheme(pref) {
  currentPref = ['system', 'light', 'dark'].includes(pref) ? pref : 'system';
  try {
    localStorage.setItem(STORAGE_KEY, currentPref);
  } catch {
    // storage unavailable (private mode); the server copy still persists
  }
  paint();
}

media.addEventListener('change', () => {
  if (currentPref === 'system') paint();
});

paint();
