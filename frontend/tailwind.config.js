/** @type {import('tailwindcss').Config} */
export default {
  content: ['./index.html', './src/**/*.{js,jsx}'],
  theme: {
    extend: {
      colors: {
        navy: { 950: '#09182a', 900: '#10243b', 800: '#18334f' },
        ocean: {
          900: '#0b485e',
          800: '#0f5b73',
          700: '#146b83',
          600: '#17839b',
          500: '#20a0b2',
          50: '#effbfc',
        },
        canvas: '#f4f7fa',
      },
      boxShadow: { card: '0 8px 28px rgba(15, 37, 61, 0.06)' },
    },
  },
  plugins: [],
}
