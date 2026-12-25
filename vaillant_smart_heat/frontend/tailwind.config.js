/** @type {import('tailwindcss').Config} */
export default {
  future: {
    hoverOnlyWhenSupported: true,
  },
  content: ['./index.html', './src/**/*.{js,ts,jsx,tsx}'],
  theme: {
    extend: {
      opacity: {
        12: '0.12',
        14: '0.14',
        16: '0.16',
        18: '0.18',
        22: '0.22',
        24: '0.24',
        28: '0.28',
        36: '0.36',
        38: '0.38',
        42: '0.42',
        58: '0.58',
        68: '0.68',
        72: '0.72',
        78: '0.78',
        88: '0.88',
      },
      colors: {
        flame: {
          50: '#fff7ed',
          100: '#ffedd5',
          500: '#f97316',
          600: '#ea580c',
        },
      },
    },
  },
  plugins: [],
};
