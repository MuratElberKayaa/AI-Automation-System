// Tailwind CDN tema yapılandırması (CSP uyumu için satır içi script yerine ayrı dosya)
tailwind.config = {
  theme: {
    extend: {
      colors: {
        navy: {
          800: '#0f294a',
          900: '#091b33',
        },
      },
    },
  },
};
