/** @type {import('tailwindcss').Config} */

/*
 * Semantic palette (FE-9 / FE-24)
 * -------------------------------
 * Use `primary-*` (brand teal) and `success-*` (alias of green) in NEW markup.
 * The legacy `blue-*` and `teal-*` utilities are deliberately kept as ALIASES of
 * `primary-*` so the ~thousands of existing `bg-blue-600` / `text-teal-600` uses keep
 * working unchanged (blue is NOT real blue in this app). Migration path: when you touch a
 * template, rename blue-/teal- to primary- (codemod: scripts/codemods, e.g.
 * `bg-blue-600` -> `bg-primary-600`); once no `blue-`/`teal-` utilities remain, drop the
 * aliases below. The 600/700/800 steps follow the CSS variables in css/theme.css so the
 * public-form themes can still recolour buttons globally.
 *
 * Contrast (white text / white background, WCAG 2.x, computed by
 * app/utils/accessibility/contrast.py; see tests/unit/test_frontend_assets.py):
 *   primary-600 #0f766e 5.47:1 (was teal-600, failed AA)   success-600 #15803d 5.02:1 (was green-600, failed AA)
 *   text-gray-400 is remapped to gray-500 (#6b7280, 4.83:1 on white; was #9ca3af 2.54:1).
 */
const primary = {
  50: '#f0fdfa',
  100: '#ccfbf1',
  200: '#99f6e4',
  300: '#5eead4',
  400: '#2dd4bf',
  500: '#14b8a6',
  600: 'var(--btn-primary, #0f766e)',
  700: 'var(--btn-primary-hover, #115e59)',
  800: 'var(--btn-primary-active, #134e4a)',
  900: '#134e4a',
};

const green = {
  50: '#f0fdf4',
  100: '#dcfce7',
  200: '#bbf7d0',
  300: '#86efac',
  400: '#4ade80',
  500: '#22c55e',
  600: 'var(--btn-success, #15803d)',
  700: 'var(--btn-success-hover, #166534)',
  800: 'var(--btn-success-active, #14532d)',
  900: '#14532d',
};

module.exports = {
  content: [
    "./app/templates/**/*.html",
    "./app/static/js/**/*.js",
    "./plugins/**/templates/**/*.html"
  ],
  safelist: [
    'bg-yellow-600',
    'bg-yellow-700',
    'hover:bg-yellow-700',
    'focus:ring-yellow-600',
    'bg-teal-600',
    'hover:bg-teal-700',
    'bg-amber-600',
    'bg-amber-700',
    'hover:bg-amber-700',
    'focus:ring-amber-500',
    // Semantic palette: classes assembled dynamically in JS/Jinja must be listed here.
    'bg-primary-600',
    'hover:bg-primary-700',
    'text-primary-600',
    'text-primary-700',
    'border-primary-600',
    'focus:ring-primary-500',
    'bg-success-600',
    'hover:bg-success-700'
  ],
  theme: {
    screens: {
      sm: '640px',
      md: '768px',
      lg: '1024px',
      xl: '1100px',
      '2xl': '1536px',
    },
    extend: {
      colors: {
        primary,
        success: green,
        // Legacy aliases (see header comment). Do not add new usages.
        blue: primary,
        teal: primary,
        green,
      },
      // `text-gray-400` was 2.5:1 on white. Remap to gray-500 for text only (borders,
      // backgrounds and placeholders keep the real gray-400). On dark backgrounds use
      // `text-gray-300` explicitly.
      textColor: {
        gray: {
          400: '#6b7280',
        },
      },
    },
  },
  plugins: [
    require('@tailwindcss/forms')
  ],
}
