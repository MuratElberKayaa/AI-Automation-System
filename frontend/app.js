const state = {
  replies: [],
  selectedReplyId: null,
  user: null,
  testEndpointsEnabled: false,
};

function getCookie(name) {
  const match = document.cookie
    .split(';')
    .map((c) => c.trim())
    .find((c) => c.startsWith(`${name}=`));
  return match ? decodeURIComponent(match.substring(name.length + 1)) : '';
}

// Oturum çerezi (HttpOnly) tarayıcı tarafından otomatik gönderilir; durum değiştiren
// isteklerde Double-Submit CSRF anahtarı X-CSRF-Token başlığına eklenir.
async function apiFetch(url, options = {}) {
  const method = (options.method || 'GET').toUpperCase();
  const headers = new Headers(options.headers || {});
  if (!['GET', 'HEAD', 'OPTIONS'].includes(method)) {
    const csrf = getCookie('bogazici_csrf');
    if (csrf) headers.set('X-CSRF-Token', csrf);
  }
  const res = await fetch(url, { ...options, method, headers, credentials: 'same-origin' });
  if (res.status === 401 && !url.startsWith('/api/auth/login')) {
    showLogin();
  }
  return res;
}

async function safeJson(res) {
  try {
    return await res.json();
  } catch (_) {
    return {};
  }
}

function showLogin(message) {
  document.getElementById('login-overlay').classList.remove('hidden');
  const errEl = document.getElementById('login-error');
  if (message) {
    errEl.textContent = message;
    errEl.classList.remove('hidden');
  } else {
    errEl.classList.add('hidden');
  }
}

function applySession(user, testEnabled) {
  state.user = user;
  state.testEndpointsEnabled = Boolean(testEnabled);
  document.getElementById('login-overlay').classList.add('hidden');
  document.getElementById('current-user-badge').textContent = `${user.full_name} (${user.role})`;
  document.getElementById('btn-simulate-reply').classList.toggle('hidden', !state.testEndpointsEnabled);
  const canWrite = user.role === 'ADMIN' || user.role === 'SALES';
  ['btn-open-csv', 'btn-open-campaign', 'btn-send-reply', 'btn-suppress-company'].forEach((id) => {
    const el = document.getElementById(id);
    if (el) el.classList.toggle('hidden', !canWrite);
  });
  const responderInput = document.getElementById('responder-name');
  if (!responderInput.value) responderInput.value = user.full_name;
}

const CLASSIFICATION_STYLES = {
  TEKLIF_TALEBI: { label: 'Teklif Talebi', cls: 'bg-emerald-100 text-emerald-800 border border-emerald-200' },
  YONLENDIRDI: { label: 'Yönlendirdi', cls: 'bg-blue-100 text-blue-800 border border-blue-200' },
  ILGILENIYOR: { label: 'İlgileniyor', cls: 'bg-teal-100 text-teal-800 border border-teal-200' },
  OLUMSUZ: { label: 'Olumsuz', cls: 'bg-rose-100 text-rose-800 border border-rose-200' },
  OTO_YANIT: { label: 'Oto Yanıt', cls: 'bg-slate-200 text-slate-700 border border-slate-300' },
};

const SALES_STATUS_LABELS = {
  WAITING_MANUAL_REPLY: 'Manuel Yanıt Bekliyor',
  REPLIED: 'Yanıtlandı',
  PROPOSAL_SENT: 'Teklif Gönderildi',
  CALLED: 'Arandı',
  CLOSED: 'Kapatıldı',
};

const QUICK_TEMPLATES = {
  kesif: (companyName, service) =>
    `Sayın Yetkili,\n\nİlginiz için teşekkür ederiz. ${companyName} tesisinizdeki ${service || 'su arıtma'} ihtiyacı için uzman mühendis ekibimizle yerinde ücretsiz keşif ve ham su analizi planlamak isteriz.\n\nBu hafta içinde hangi gün ve saat aralığı sizin için uygun olur?\n\nSaygılarımızla,\nBoğaziçi Su Arıtım Teknolojileri\nwww.bogazicisu.com | info@bogazicisu.com`,
  kapasite: (companyName, service) =>
    `Sayın Yetkili,\n\n${companyName} için en verimli ${service || 'sistem'} kapasitesini ve doğru fiyatlandırmayı sunabilmemiz adına günlük/saatlik su tüketim debisi (m³/gün veya L/saat) ile mevcut şebeke/kuyu suyu kaynağı bilgisini paylaşabilir misiniz?\n\nBilgileriniz doğrultusunda teknik teklifimizi aynı gün ileteceğiz.\n\nSaygılarımızla,\nBoğaziçi Su Arıtım Teknolojileri\nwww.bogazicisu.com | info@bogazicisu.com`,
  katalog: (companyName) =>
    `Sayın Yetkili,\n\n${companyName} ile paylaşmak üzere 2006'dan bu yana tamamladığımız THY, Turkish Technic, Başakşehir Çam ve Sakura Şehir Hastanesi, İTÜ, Beko ve BİM gibi kurumsal projelerimizi içeren referans listemiz ile teknik ürün kataloğumuzu bilgilerinize sunarız.\n\nDetaylı görüşmek üzere dönüşünüzü bekleriz.\n\nSaygılarımızla,\nBoğaziçi Su Arıtım Teknolojileri\nwww.bogazicisu.com | info@bogazicisu.com`,
};

function escapeHtml(str) {
  if (!str) return '';
  return String(str)
    .replaceAll('&', '&amp;')
    .replaceAll('<', '&lt;')
    .replaceAll('>', '&gt;')
    .replaceAll('"', '&quot;')
    .replaceAll("'", '&#39;');
}

function formatDate(isoStr) {
  if (!isoStr) return '-';
  return new Date(isoStr).toLocaleString('tr-TR', {
    day: '2-digit',
    month: '2-digit',
    year: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
  });
}

function showToast(message, type = 'info') {
  const container = document.getElementById('toast-container');
  const colors = {
    success: 'bg-emerald-700 text-white',
    warning: 'bg-amber-600 text-white',
    error: 'bg-rose-700 text-white',
    info: 'bg-navy-800 text-white',
  };
  const el = document.createElement('div');
  el.className = `px-4 py-2.5 rounded-lg shadow-lg text-xs font-medium ${colors[type] || colors.info}`;
  el.textContent = message;
  container.appendChild(el);
  setTimeout(() => el.remove(), 4500);
}

async function fetchStats() {
  try {
    const res = await apiFetch('/api/stats');
    if (!res.ok) return;
    const data = await res.json();
    document.getElementById('kpi-quota').textContent = `${data.sent_today} / ${data.daily_limit}`;
    document.getElementById('kpi-queued').textContent = data.total_queued;
    document.getElementById('kpi-pending-replies').textContent = data.new_replies_count;
  } catch (err) {
    console.error('Stats error:', err);
  }
}

async function fetchReplies() {
  const classification = document.getElementById('filter-classification').value;
  const salesStatus = document.getElementById('filter-sales-status').value;
  const params = new URLSearchParams();
  if (classification) params.set('classification', classification);
  if (salesStatus) params.set('sales_status', salesStatus);

  const res = await apiFetch(`/api/replies?${params.toString()}`);
  if (!res.ok) {
    showToast('Gelen yanıtlar yüklenemedi.', 'error');
    return;
  }
  state.replies = await res.json();
  renderRepliesList();

  if (state.selectedReplyId) {
    const stillExists = state.replies.find((r) => r.id === state.selectedReplyId);
    if (stillExists) {
      renderReplyDetail(stillExists);
    } else {
      state.selectedReplyId = null;
      document.getElementById('detail-panel').classList.add('hidden');
      document.getElementById('detail-empty').classList.remove('hidden');
    }
  }
}

function renderRepliesList() {
  const listEl = document.getElementById('replies-list');
  document.getElementById('replies-count-badge').textContent = state.replies.length;

  if (state.replies.length === 0) {
    listEl.innerHTML = `<div class="p-6 text-center text-xs text-slate-400">Filtreye uygun müşteri yanıtı bulunamadı.</div>`;
    return;
  }

  listEl.innerHTML = state.replies
    .map((reply) => {
      const style = CLASSIFICATION_STYLES[reply.classification] || {
        label: reply.classification || 'Diğer',
        cls: 'bg-slate-100 text-slate-700',
      };
      const isSelected = reply.id === state.selectedReplyId;
      const companyName = reply.company?.company_name || reply.sender_email;
      const sector = reply.company?.sector || 'Belirsiz';
      const statusLabel = SALES_STATUS_LABELS[reply.sales_status] || reply.sales_status;

      return `
        <button type="button" data-reply-id="${reply.id}"
          class="reply-item w-full text-left p-3.5 hover:bg-blue-50/60 transition ${isSelected ? 'bg-blue-50 border-l-4 border-blue-600' : ''}">
          <div class="flex items-center justify-between gap-2 mb-1">
            <span class="text-xs font-bold text-navy-900 truncate">${reply.is_test ? '<span class="text-amber-600">[TEST]</span> ' : ''}${escapeHtml(companyName)}</span>
            <span class="text-[10px] font-semibold px-2 py-0.5 rounded-full whitespace-nowrap ${style.cls}">
              ${escapeHtml(style.label)}
            </span>
          </div>
          <div class="text-xs font-medium text-slate-700 truncate">${escapeHtml(reply.subject || '(Konu yok)')}</div>
          <div class="flex items-center justify-between gap-2 mt-1.5 text-[11px] text-slate-500">
            <span class="px-1.5 py-0.5 rounded bg-slate-100 text-slate-600">${escapeHtml(sector)}</span>
            <span>${escapeHtml(statusLabel)} &bull; ${formatDate(reply.received_at)}</span>
          </div>
        </button>
      `;
    })
    .join('');

  listEl.querySelectorAll('.reply-item').forEach((btn) => {
    btn.addEventListener('click', () => {
      const id = Number(btn.dataset.replyId);
      const selected = state.replies.find((r) => r.id === id);
      if (selected) {
        state.selectedReplyId = id;
        renderRepliesList();
        renderReplyDetail(selected);
      }
    });
  });
}

function renderReplyDetail(reply) {
  document.getElementById('detail-empty').classList.add('hidden');
  document.getElementById('detail-panel').classList.remove('hidden');

  const companyName = reply.company?.company_name || 'Eşleşmemiş Gönderici';
  const sector = reply.company?.sector || 'Belirsiz Sektör';
  const service = reply.company?.target_service || 'Genel Su Arıtma';
  const iys = reply.company?.iys_status || '-';
  const style = CLASSIFICATION_STYLES[reply.classification] || {
    label: reply.classification || 'Diğer',
    cls: 'bg-slate-100 text-slate-700',
  };

  document.getElementById('detail-company-name').textContent = companyName;
  document.getElementById('detail-sender-email').textContent = reply.sender_email;
  document.getElementById('detail-sector').textContent = `Sektör: ${sector}`;
  document.getElementById('detail-service').textContent = `Hizmet: ${service}`;
  document.getElementById('detail-iys').textContent = `İYS: ${iys}`;

  const badge = document.getElementById('detail-classification-badge');
  badge.className = `text-[11px] font-semibold px-2 py-0.5 rounded-full ${style.cls}`;
  badge.textContent = style.label;

  document.getElementById('detail-status-select').value = reply.sales_status;

  const subjectInput = document.getElementById('response-subject');
  const rawSubj = reply.subject || 'Su Arıtma Çözümleri';
  subjectInput.value = rawSubj.toLowerCase().startsWith('re:') ? rawSubj : `Re: ${rawSubj}`;

  const threadEl = document.getElementById('conversation-thread');
  const blocks = [];

  if (reply.outbound_email) {
    blocks.push(`
      <div class="bg-white border border-blue-200 rounded-lg p-3 shadow-xs">
        <div class="flex items-center justify-between text-[11px] text-blue-800 font-semibold mb-1">
          <span>Giden Kampanya Maili (info@bogazicisu.com)</span>
          <span>${formatDate(reply.outbound_email.sent_at)}</span>
        </div>
        <div class="text-xs font-semibold text-slate-800 mb-1">${escapeHtml(reply.outbound_email.subject)}</div>
        <pre class="text-xs text-slate-600 whitespace-pre-wrap font-sans">${escapeHtml(reply.outbound_email.body_rendered)}</pre>
      </div>
    `);
  }

  blocks.push(`
    <div class="bg-emerald-50/70 border border-emerald-200 rounded-lg p-3 shadow-xs">
      <div class="flex items-center justify-between text-[11px] text-emerald-800 font-semibold mb-1">
        <span>Müşteri Yanıtı (${escapeHtml(reply.sender_email)})</span>
        <span>${formatDate(reply.received_at)}</span>
      </div>
      <div class="text-xs font-semibold text-slate-800 mb-1">${escapeHtml(reply.subject || '')}</div>
      <pre class="text-xs text-slate-700 whitespace-pre-wrap font-sans">${escapeHtml(reply.body_text || '')}</pre>
    </div>
  `);

  const MANUAL_STATUS_BADGES = {
    SENT: { label: 'Gönderildi', cls: 'bg-emerald-100 text-emerald-800 border border-emerald-200' },
    PROCESSING: { label: 'Gönderiliyor', cls: 'bg-blue-100 text-blue-800 border border-blue-200' },
    FAILED: { label: 'Başarısız', cls: 'bg-rose-100 text-rose-800 border border-rose-200' },
    UNCERTAIN: { label: 'Belirsiz (UNCERTAIN)', cls: 'bg-amber-100 text-amber-900 border border-amber-300' },
  };

  let hasUncertainOrProcessing = false;
  (reply.manual_responses || []).forEach((mr) => {
    const st = mr.status || 'SENT';
    if (st === 'UNCERTAIN' || st === 'PROCESSING') hasUncertainOrProcessing = true;
    const badgeInfo = MANUAL_STATUS_BADGES[st] || MANUAL_STATUS_BADGES.SENT;
    const extraNotice = st === 'UNCERTAIN'
      ? `<div class="mt-2 p-2 rounded bg-amber-50 border border-amber-300 text-[11px] text-amber-900">Mesajın SMTP sunucusuna ulaşıp ulaşmadığı kesin olarak doğrulanamadı. Çift gönderimi önlemek için otomatik tekrar yapılmadı.</div>`
      : '';
    blocks.push(`
      <div class="bg-navy-900/5 border border-navy-800/20 rounded-lg p-3 shadow-xs">
        <div class="flex items-center justify-between gap-2 text-[11px] text-navy-900 font-semibold mb-1">
          <span>Temsilci Yanıtı: ${escapeHtml(mr.responder_name)} (info@bogazicisu.com)</span>
          <span class="flex items-center gap-1.5">
            <span class="text-[10px] font-semibold px-1.5 py-0.5 rounded-full ${badgeInfo.cls}">${escapeHtml(badgeInfo.label)}</span>
            <span>${formatDate(mr.sent_at)}</span>
          </span>
        </div>
        <div class="text-xs font-semibold text-slate-800 mb-1">${escapeHtml(mr.response_subject)}</div>
        <pre class="text-xs text-slate-700 whitespace-pre-wrap font-sans">${escapeHtml(mr.response_body)}</pre>
        ${extraNotice}
      </div>
    `);
  });

  threadEl.innerHTML = blocks.join('');

  const sendBtn = document.getElementById('btn-send-reply');
  if (sendBtn && state.user && (state.user.role === 'ADMIN' || state.user.role === 'SALES')) {
    sendBtn.disabled = hasUncertainOrProcessing;
    sendBtn.classList.toggle('opacity-50', hasUncertainOrProcessing);
    sendBtn.classList.toggle('cursor-not-allowed', hasUncertainOrProcessing);
    sendBtn.title = hasUncertainOrProcessing
      ? 'Önceki gönderim sonucu belirsiz (UNCERTAIN) veya devam ediyor; çift gönderimi önlemek için tekrar gönderim kapalı.'
      : '';
  }
}

async function refreshAll() {
  await Promise.all([fetchStats(), fetchReplies()]);
}

document.addEventListener('DOMContentLoaded', () => {
  const savedName = localStorage.getItem('bogazici_responder_name');
  if (savedName) {
    document.getElementById('responder-name').value = savedName;
  }

  document.getElementById('filter-classification').addEventListener('change', fetchReplies);
  document.getElementById('filter-sales-status').addEventListener('change', fetchReplies);
  document.getElementById('btn-refresh').addEventListener('click', refreshAll);

  // Hazır yanıt şablonları
  document.querySelectorAll('.tpl-btn').forEach((btn) => {
    btn.addEventListener('click', () => {
      const reply = state.replies.find((r) => r.id === state.selectedReplyId);
      if (!reply) return;
      const companyName = reply.company?.company_name || 'Sayın Yetkili';
      const service = reply.company?.target_service || 'su arıtma sistemleri';
      const fn = QUICK_TEMPLATES[btn.dataset.template];
      if (fn) {
        document.getElementById('response-body').value = fn(companyName, service);
      }
    });
  });

  // Durum güncelleme
  document.getElementById('detail-status-select').addEventListener('change', async (e) => {
    if (!state.selectedReplyId) return;
    const res = await apiFetch(`/api/replies/${state.selectedReplyId}/status`, {
      method: 'PATCH',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sales_status: e.target.value }),
    });
    if (res.ok) {
      showToast('Satış durumu güncellendi.', 'success');
      await refreshAll();
    } else {
      showToast('Durum güncellenemedi.', 'error');
    }
  });

  // Manuel yanıt gönderimi
  document.getElementById('respond-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    if (!state.selectedReplyId) return;

    const responderName = document.getElementById('responder-name').value.trim();
    const responseSubject = document.getElementById('response-subject').value.trim();
    const responseBody = document.getElementById('response-body').value.trim();

    localStorage.setItem('bogazici_responder_name', responderName);
    const submitBtn = document.getElementById('btn-send-reply');
    submitBtn.disabled = true;
    submitBtn.textContent = 'Gönderiliyor...';

    try {
      const res = await apiFetch(`/api/replies/${state.selectedReplyId}/respond`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          responder_name: responderName,
          response_subject: responseSubject,
          response_body: responseBody,
        }),
      });
      const data = await safeJson(res);
      if (!res.ok) {
        showToast(data.detail || 'Yanıt gönderilemedi.', res.status === 502 ? 'warning' : 'error');
        await refreshAll();
        return;
      }
      document.getElementById('response-body').value = '';
      showToast(
        data.dry_run ? `Simüle Gönderim (Dry-Run): ${data.message}` : data.message,
        data.dry_run ? 'warning' : 'success'
      );
      await refreshAll();
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = 'Kurumsal E-posta Olarak Gönder';
    }
  });

  // Test yanıtı simülasyonu
  document.getElementById('btn-simulate-reply').addEventListener('click', async () => {
    const res = await apiFetch('/api/replies/simulate-inbound', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({}),
    });
    if (res.ok) {
      const created = await res.json();
      state.selectedReplyId = created.id;
      showToast('Örnek müşteri yanıtı oluşturuldu.', 'success');
      await refreshAll();
    } else {
      const err = await safeJson(res);
      showToast(err.detail || 'Simülasyon başarısız.', 'error');
    }
  });

  // Modallar
  const modalCsv = document.getElementById('modal-csv');
  const modalCampaign = document.getElementById('modal-campaign');

  document.getElementById('btn-open-csv').addEventListener('click', () => {
    document.getElementById('csv-result').classList.add('hidden');
    modalCsv.classList.remove('hidden');
  });
  document.getElementById('btn-open-campaign').addEventListener('click', () => {
    document.getElementById('campaign-result').classList.add('hidden');
    modalCampaign.classList.remove('hidden');
  });
  document.querySelectorAll('.close-modal').forEach((btn) => {
    btn.addEventListener('click', () => {
      modalCsv.classList.add('hidden');
      modalCampaign.classList.add('hidden');
    });
  });

  document.getElementById('form-csv').addEventListener('submit', async (e) => {
    e.preventDefault();
    const fileInput = document.getElementById('csv-file-input');
    if (!fileInput.files[0]) return;

    const formData = new FormData();
    formData.append('file', fileInput.files[0]);

    const res = await apiFetch('/api/companies/import-csv', { method: 'POST', body: formData });
    const data = await safeJson(res);
    const resultEl = document.getElementById('csv-result');
    resultEl.classList.remove('hidden');
    if (res.ok) {
      resultEl.textContent = `Eklenen: ${data.added} | Mükerrer Atlanan: ${data.skipped_duplicate} | Ret Listesinde: ${data.skipped_suppressed || 0} | Hata: ${data.errors.length}`;
      showToast('CSV içe aktarma tamamlandı.', 'success');
      await refreshAll();
    } else {
      resultEl.textContent = data.detail || 'CSV yükleme hatası.';
    }
  });

  document.getElementById('form-campaign').addEventListener('submit', async (e) => {
    e.preventDefault();
    const sectorKey = document.getElementById('campaign-sector-key').value;
    const batchLimit = Number(document.getElementById('campaign-batch-limit').value) || 40;

    const res = await apiFetch('/api/campaigns/schedule', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ sector_key: sectorKey, batch_limit: batchLimit }),
    });
    const data = await safeJson(res);
    const resultEl = document.getElementById('campaign-result');
    resultEl.classList.remove('hidden');
    if (res.ok) {
      resultEl.textContent = `${data.scheduled_count} firma kuyruğa alındı. Kalan günlük kota: ${data.remaining_quota_after}`;
      showToast(`${data.scheduled_count} e-posta kuyruğa eklendi.`, 'success');
      await refreshAll();
    } else {
      resultEl.textContent = data.detail || 'Kampanya planlama hatası.';
    }
  });

  // Firmayı merkezi ret listesine ekleme
  document.getElementById('btn-suppress-company').addEventListener('click', async () => {
    const reply = state.replies.find((r) => r.id === state.selectedReplyId);
    if (!reply || !reply.company) {
      showToast('Bu yanıt bir firmayla eşleşmediği için ret listesine eklenemiyor.', 'warning');
      return;
    }
    if (!window.confirm(`${reply.company.company_name} tüm kampanyalar için ret listesine eklenecek ve bekleyen gönderimler iptal edilecek. Onaylıyor musunuz?`)) {
      return;
    }
    const res = await apiFetch(`/api/companies/${reply.company.id}/suppress`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ reason: 'MANUAL_OPT_OUT', notes: `Panel - yanıt #${reply.id}` }),
    });
    const data = await safeJson(res);
    if (res.ok) {
      showToast(`Ret listesine eklendi. İptal edilen bekleyen e-posta: ${data.cancelled_emails}`, 'success');
      await refreshAll();
    } else {
      showToast(data.detail || 'Ret işlemi başarısız.', 'error');
    }
  });

  // Giriş / çıkış
  document.getElementById('login-form').addEventListener('submit', async (e) => {
    e.preventDefault();
    const username = document.getElementById('login-username').value.trim();
    const password = document.getElementById('login-password').value;
    const res = await apiFetch('/api/auth/login', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username, password }),
    });
    const data = await safeJson(res);
    document.getElementById('login-password').value = '';
    if (!res.ok) {
      showLogin(data.detail || 'Giriş başarısız.');
      return;
    }
    applySession(data.user, data.test_endpoints_enabled);
    await refreshAll();
  });

  document.getElementById('btn-logout').addEventListener('click', async () => {
    await apiFetch('/api/auth/logout', { method: 'POST' });
    state.user = null;
    state.replies = [];
    state.selectedReplyId = null;
    showLogin();
  });

  // Mevcut oturumu doğrula; geçerliyse paneli yükle
  (async () => {
    const res = await apiFetch('/api/auth/me');
    if (res.ok) {
      const data = await safeJson(res);
      applySession(data.user, data.test_endpoints_enabled);
      await refreshAll();
    } else {
      showLogin();
    }
  })();
});
