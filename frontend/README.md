# Satış Operasyon Paneli (Frontend)

Boğaziçi Su Arıtım B2B satış ekibinin gelen müşteri yanıtlarını incelediği, CSV içe aktardığı, sektörel kampanya planladığı ve **Human-in-the-Loop** ilkesiyle kurumsal manuel yanıt gönderdiği web arayüzü (`index.html`, `app.js`, `tailwind-config.js`).

- Kimlik doğrulama: `HttpOnly` JWT oturum çerezi + `X-CSRF-Token` Double-Submit koruması.
- Rol duyarlı arayüz: `ADMIN`, `SALES` ve `VIEWER` yetkilerine göre aksiyon butonları kontrol edilir.
- XSS koruması: Tüm dinamik içerikler `escapeHtml()` ile güvenli şekilde işlenir.
