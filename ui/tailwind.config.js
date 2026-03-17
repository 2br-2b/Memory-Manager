/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{js,ts,jsx,tsx}"],
  darkMode: "class",
  theme: {
    extend: {
      colors: {
        brand: {
          50: "#f0f4ff",
          100: "#dde8ff",
          200: "#c3d4ff",
          300: "#9db5ff",
          400: "#748bff",
          500: "#4f62fa",
          600: "#3b44ef",
          700: "#3135d3",
          800: "#2a2baa",
          900: "#282a86",
        },
      },
    },
  },
  plugins: [],
};
