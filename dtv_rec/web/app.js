'use strict';
const $ = (s, r = document) => r.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const pad = n => String(n).padStart(2, '0');
const DIAS = ['Dom', 'Seg', 'Ter', 'Qua', 'Qui', 'Sex', 'Sáb'];
const DIAS_LONGO = ['domingo', 'segunda', 'terça', 'quarta', 'quinta', 'sexta', 'sábado'];
const cap = s => s.charAt(0).toUpperCase() + s.slice(1);
const hm = iso => (iso ? iso.slice(11, 16) : '');
const dm = iso => (iso ? `${iso.slice(8, 10)}/${iso.slice(5, 7)}` : '');
const hms = s => { s = Math.max(0, Math.round(s || 0)); return `${pad(Math.floor(s / 3600))}:${pad(Math.floor(s % 3600 / 60))}:${pad(s % 60)}`; };
const localIso = d => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
const minsOf = t => { const [h, m] = t.split(':').map(Number); return h * 60 + m; };
const hmOf = m => { m = ((m % 1440) + 1440) % 1440; return `${pad(Math.floor(m / 60))}:${pad(m % 60)}`; };
const DEFAULT_NAME = '{data}_{hora}_{programa}';

const S = {
  view: localStorage.getItem('dtv_view') || 'a', cfgTab: 'g', theme: localStorage.getItem('dtv_theme') || 'auto',
  status: null, schedules: [], history: [], channels: [], chError: '', epgCh: '', epg: null, epgError: '', config: {}, hw: null, traces: [],
  collapsed: new Set(JSON.parse(localStorage.getItem('dtv_epg_collapsed') || '[]')),
  modal: null, statusRun: '', edit: null, sig: {}, tuneOut: '', verifyOut: '',
};

async function api(path, method = 'GET', body) {
  const opt = { method, headers: { 'Content-Type': 'application/json' } };
  if (body !== undefined) opt.body = JSON.stringify(body);
  const r = await fetch('/api/' + path, opt);
  let d = null;
  try { d = await r.json(); } catch (e) { /* sem corpo */ }
  if (!r.ok) throw new Error((d && d.error) || `Erro ${r.status}`);
  return d;
}
function toast(msg) {
  const t = document.createElement('div');
  t.className = 'toast'; t.setAttribute('role', 'status'); t.textContent = msg;
  document.body.appendChild(t);
  setTimeout(() => t.remove(), 4500);
}
const changed = (key, data) => { const s = JSON.stringify(data); if (S.sig[key] === s) return false; S.sig[key] = s; return true; };

// classificação indicativa: L, 6, 10, 12, 14, 16, 18; prefixo A = autoclassificação (A18, AL)
function rating(r) {
  const m = /^(A)?\s*(L|6|10|12|14|16|18)$/i.exec(String(r || '').trim());
  if (!m) return r ? `<span class="rt rt-x" title="Classificação">${esc(r)}</span>` : '';
  const code = m[2].toUpperCase();
  const tip = (code === 'L' ? 'Livre para todos os públicos' : `Não recomendado para menores de ${code} anos`) + (m[1] ? ' (autoclassificação)' : '');
  return `<span class="rt rt-${code}${m[1] ? ' a' : ''}" title="${tip}" aria-label="${tip}">${m[1] ? 'A' : ''}${code}</span>`;
}

// ───────────── cabeçalho ─────────────
function renderNav() {
  const tabs = [['a', 'Agendamentos'], ['g', 'Gravações'], ['e', 'EPG'], ['c', 'Configurações']];
  $('#nav').innerHTML = tabs.map(([k, t]) => `<button data-act="nav" data-v="${k}" class="${S.view === k ? 'on' : ''}"${S.view === k ? ' aria-current="page"' : ''}>${t}</button>`).join('');
}
function renderPills() {
  const st = S.status, l = st && st.link;
  let tv;
  if (!l) tv = '<span class="pill"><i class="dot warn"></i>Verificando a TV…</span>';
  else if (l.connected && l.forward && l.api) tv = `<span class="pill" tabindex="0" title="Endereço da TV"><i class="dot"></i><span class="sw"><span class="a">TV conectada</span><span class="b">${esc(l.device)}</span></span></span>`;
  else tv = `<span class="pill"><i class="dot bad"></i>${esc(l.message || 'TV indisponível')}</span>`;
  $('#pills').innerHTML = tv;
}
function applyTheme() { $('#app').className = 'app ' + S.theme; }

// ───────────── Agendamentos ─────────────
const isLive = s => s === 'recording' || s === 'packaging';
function groupLabel(date) {
  if (!date) return 'Sem próxima ocorrência';
  const [y, m, d] = date.split('-').map(Number);
  const lab = `${cap(DIAS_LONGO[new Date(y, m - 1, d).getDay()])}, ${pad(d)}/${pad(m)}/${y}`;
  return date === localIso(new Date()) ? 'Hoje · ' + lab : lab;
}
function renderBanner() {
  const all = S.status ? S.status.runs : [];
  let h = all.filter(r => isLive(r.state)).map(r => {
    const el = (r.live && r.live.elapsed) || 0, rec = (r.live && r.live.recorded) || 0, left = Math.max(0, r.planned_s - el);
    const pct = r.planned_s ? Math.min(100, Math.round(100 * el / r.planned_s)) : 0;
    return `<button class="live" type="button" data-act="status" data-run="${r.id}">
<div><div class="small" style="font-weight:700;color:var(--rec)">${r.state === 'packaging' ? 'EMPACOTANDO' : 'GRAVANDO AGORA'}</div>
<div style="font-family:'DM Serif Display',serif;font-size:21px;margin:2px 0">${esc(r.nome)}</div><div class="small">${esc(r.canal_nome)} · termina às ${hm(r.rec_end)}</div></div>
<div><div class="small" style="display:flex;justify-content:space-between;margin-bottom:6px"><span>${pct}% de ${hms(r.planned_s)}</span><span>restam ${hms(left)}</span></div>
<div class="bar6" role="img" aria-label="${pct}% gravado"><i style="width:${pct}%"></i></div></div>
<div style="text-align:right"><div style="font-size:22px;font-weight:500">${hms(rec)}</div><div class="small" style="color:var(--ac);font-weight:700">Ver status ›</div></div></button>`;
  }).join('');
  h += all.filter(r => !isLive(r.state)).map(r => `<p class="small" style="margin:0 0 10px">${esc(r.nome)}: ${esc(r.message || r.state)}</p>`).join('');
  const el = $('#live'); if (el) el.innerHTML = h;
}
function renderAgend() {
  const groups = [];
  for (const r of S.schedules) {
    const g = r.proxima || '';
    let last = groups[groups.length - 1];
    if (!last || last.g !== g) { last = { g, rows: [] }; groups.push(last); }
    last.rows.push(r);
  }
  const body = groups.map(g => `<tbody><tr class="g"><td class="g" colspan="5"><div class="dgh">${esc(groupLabel(g.g))}</div></td></tr>` + g.rows.map(r => {
    const live = isLive(r.run_state), on = r.ativo_efetivo !== false;
    const chip = live ? '<span class="st rec">Gravando</span>' : (!on ? '<span class="st">Desativado</span>' : '');
    const acts = live ? `<button class="btn sm sec" data-act="status" data-run="${r.run_id}">Status</button>`
      : `<button class="btn sm sec" data-act="edit" data-id="${r.id}">Editar</button><button class="btn sm dng" data-act="del" data-id="${r.id}">Excluir</button>`;
    const hor = r.inicio_real ? `${r.inicio_real} – ${r.fim_real}` : `${r.ini} – ${r.fim}`;
    return `<tr class="r${on ? '' : ' off'}${live ? ' rec' : ''}"><td class="w1"><input class="tg" type="checkbox" role="switch" data-act="toggle" data-id="${r.id}" ${on ? 'checked' : ''} aria-label="Ativar ${esc(r.nome)}"></td>
<td class="w1 cn">${esc(r.canal_nome)}</td><td class="w1 hr">${hor}</td>
<td><button class="lnk" data-act="${live ? 'status' : 'edit'}" data-id="${r.id}" data-run="${r.run_id}">${esc(r.nome)}</button></td>
<td class="sts"><span class="stc">${chip}</span><span class="acts">${acts}</span></td></tr>`;
  }).join('') + '</tbody>').join('');
  $('#view').innerHTML = `<div class="page-title title-button">
<h1>Agendamentos <span class="mu">(${S.schedules.length})</span></h1>
<button class="btn" data-act="new">Novo agendamento</button></div><div id="live"></div>
${S.schedules.length ? `<div class="list"><table class="rows">${body}</table></div>`
    : '<div class="card"><div class="empty">Nenhum agendamento. Crie um em “Novo agendamento” ou escolha um programa no EPG.</div></div>'}`;
  renderBanner();
}

// ───────────── Gravações ─────────────
const ESTADO = { done: ['ok', 'Concluída'], stopped: ['ok', 'Parada'], partial: ['warn', 'Parcial'], failed: ['err', 'Falhou'], missed: ['warn', 'Perdida'], interrupted: ['warn', 'Interrompida'] };
function traceHtml(lines) {
  return `<ul class="trace">${lines.map(l => { const m = /^\s*([\d.]+)s\s+(\S+)\s*(.*)$/.exec(l) || [0, '', '', l]; return `<li><span>${esc(m[1])}s</span><b>${esc(m[2])}</b><span>${esc(m[3])}</span></li>`; }).join('')}</ul>`;
}
function renderGrav() {
  const rows = S.history.map(h => {
    const [cls, txt] = ESTADO[h.estado] || ['', h.estado];
    const dur = h.duracao_s ? ` (${hms(h.duracao_s)})` : '';
    const msg = h.mensagem && h.estado !== 'stopped' ? `<div class="wrap">${esc(h.mensagem)}</div>` : '';
    const dg = h.diagnostico && h.diagnostico.length ? `<details class="dg"><summary>Ver diagnóstico da sintonia</summary>${traceHtml(h.diagnostico)}</details>` : '';
    return `<div class="rr"><div class="d"><b>${dm(h.inicio)}/${(h.inicio || '').slice(0, 4)}</b><span class="mu">${hm(h.inicio)}${dur}</span></div><div class="mu">${esc(h.canal_nome)}</div>
<div class="t"><b>${esc(h.nome)}</b>${h.arquivo ? `<div class="wrap" title="${esc(h.arquivo)}">${esc(h.arquivo)}</div>` : ''}${msg}${dg}</div><div><span class="st ${cls}">${esc(txt)}</span></div></div>`;
  }).join('');
  $('#view').innerHTML = `<div class="page-title"><h1>Gravações <span class="mu">(${S.history.length})</span></h1></div>
${S.history.length ? rows : '<div class="card"><div class="empty">Nenhuma gravação ainda.</div></div>'}`;
}

// ───────────── EPG ─────────────
function renderEpg() {
  const side = S.channels.map(c => `<button class="ch${c.id === S.epgCh ? ' on' : ''}" data-act="epg-ch" data-id="${esc(c.id)}"><span>${esc(c.nome)}</span><small>${esc(c.numero)}</small></button>`).join('');
  const d = S.epg, progs = d ? d.programas : [];
  const groups = [];
  progs.forEach((p, i) => {
    const day = p.ini.slice(0, 10);
    let g = groups[groups.length - 1];
    if (!g || g.day !== day) { g = { day, items: [] }; groups.push(g); }
    g.items.push([p, i]);
  });
  const body = groups.map(g => {
    const open = !S.collapsed.has(g.day);
    return `<tbody><tr class="g"><td class="g" colspan="4"><button class="dgh" data-act="epg-day" data-day="${g.day}" aria-expanded="${open}"><span><i class="chev"></i>${esc(groupLabel(g.day))}</span><span class="n">${g.items.length} programa(s)</span></button></td></tr>` +
      g.items.map(([p, i]) => {
        const chip = p.estado === 'rec' ? '<span class="st rec">Gravando</span>' : p.estado === 'sch' ? '<span class="st sch">Agendado</span>' : '';
        const btn = p.estado ? '' : `<button class="btn sm" data-act="epg-rec" data-i="${i}">Gravar</button>`;
        return `<tr class="r clk${p.estado === 'rec' ? ' rec' : ''}" data-act="epg-info" data-i="${i}"${open ? '' : ' hidden'}><td class="w1 tt">${hm(p.ini)}</td><td class="w1 mu">${p.duracao_min} min</td>
<td><div class="tt"><button class="lnk" data-act="epg-info" data-i="${i}" title="Ver detalhes do programa">${esc(p.nome)}</button>${rating(p.classificacao)}</div><div class="sy clamp">${esc(p.sinopse)}</div></td><td class="w1">${chip}${btn}</td></tr>`;
      }).join('') + '</tbody>';
  }).join('');
  let main;
  if (S.chError) main = `<div class="card"><div class="empty">${esc(S.chError)}</div></div>`;
  else if (S.epgError) main = `<div class="card"><div class="empty">${esc(S.epgError)}</div></div>`;
  else if (!progs.length) main = '<div class="card"><div class="empty">Sem programação disponível para este canal.</div></div>';
  else main = `<div class="list"><table class="rows">${body}</table></div>`;
  $('#view').innerHTML = `<div class="page-title title-button">
<div><h1>EPG</h1>${d && d.erro ? `<div class="small">Última busca falhou: ${esc(d.erro)}</div>` : ''}</div>
<button class="btn sec" data-act="epg-refresh">Atualizar agora</button></div>
<div class="epg"><nav class="card side" aria-label="Canais">${side || '<p class="small" style="padding:8px">Sem canais.</p>'}</nav><div class="epgc">${main}</div></div>`;
}

// ───────────── Configurações ─────────────
function renderCfg() {
  const tabs = [['g', 'Gravação'], ['e', 'EPG'], ['h', 'Hardware'], ['a', 'Aparência']].map(([k, t]) => `<button class="tab${S.cfgTab === k ? ' on' : ''}" data-act="cfgtab" data-t="${k}">${t}</button>`).join('');
  const c = S.config;
  let body = '';
  if (S.cfgTab === 'g') {
    const tokens = ['data', 'hora', 'hh', 'min', 'seg', 'ano', 'mes', 'dia', 'canal', 'numero', 'programa'].map(t => `<button class="chipb" type="button" data-act="token" data-t="${t}">{${t}}</button>`).join('');
    body = `<div class="cols"><div class="col">
<div class="card"><h2>Folgas padrão</h2><div class="bd">
<div class="kv"><span class="l">Folga início (min)</span><span class="r"><input class="in num" id="c-fi" type="number" min="0" max="120" value="${esc(c.folga_antes)}"></span></div>
<div class="kv"><span class="l">Folga fim (min)</span><span class="r"><input class="in num" id="c-ff" type="number" min="0" max="120" value="${esc(c.folga_depois)}"></span></div>
<div class="small" style="padding-top:8px">Valem para todo novo agendamento, inclusive os criados pelo EPG. Cada agendamento pode mudar as suas.</div></div></div>
<div class="card"><h2>Pasta das gravações</h2><div class="bd">
<div style="padding:9px 0">
<input class="in" id="c-sd" type="text" style="width:100%" value="${esc(c.save_dir || '')}" placeholder="${esc((S.status && S.status.save_dir) || '')}" spellcheck="false"></div>
<div class="small">Vale para as próximas gravações. A pasta é criada se não existir.</div></div></div>
<div class="card"><h2>Lista de gravações</h2><div class="bd">
<div class="kv"><span class="l">Reconstrói a lista de gravações.</span><span class="r"><button class="btn sec" data-act="verify">Verificar novamente</button></span></div>
<div class="small" id="verify-out" role="status">${esc(S.verifyOut)}</div></div></div></div>
<div class="col"><div class="card"><h2>Nome da gravação</h2><div class="bd">
<div style="padding:9px 0">
<input class="in" id="c-fn" type="text" maxlength="120" style="width:100%" value="${esc(c.file_name || DEFAULT_NAME)}" spellcheck="false"></div>
<div class="chips" aria-label="Inserir campo">${tokens}</div>
<div class="small" style="margin-top:8px">{data} AAAAMMDD · {hora} HHMMSS · {hh} horas · {min} minutos · {seg} segundos · {ano} {mes} {dia} · {canal} nome do canal · {numero} número do canal · {programa}</div>
<div class="kv" style="margin-top:6px"><span class="l"><span class="small">Exemplo:</span> <b id="fn-prev"></b><div class="err" id="fn-err" role="alert" hidden style="margin:6px 0 0"></div></span>
<span class="r"><button class="btn sec sm" data-act="fn-default">Restaurar padrão</button></span></div></div></div></div></div>
<div class="savebar"><button class="btn" data-act="save-rec">Salvar</button></div>`;
  } else if (S.cfgTab === 'e') {
    const e = S.status && S.status.epg;
    body = `<div class="cols"><div class="card"><h2>Atualização do EPG</h2><div class="bd">
<div class="kv"><span class="l">Buscar o EPG na TV a cada</span><span class="r"><input class="in num" id="c-eh" type="number" min="1" max="48" value="${esc(c.epg_horas)}"> horas</span></div>
<div class="kv"><span class="l">Última atualização</span><span class="r">${e && e.atualizado ? `${hm(e.atualizado)} de ${dm(e.atualizado)}` : 'ainda não'}</span></div>
${e && e.erro ? `<div class="err" style="margin-top:8px">A última busca falhou: ${esc(e.erro)}</div>` : ''}
<div class="kv"><span class="l">Buscar agora</span><span class="r"><button class="btn sec" data-act="epg-refresh">Atualizar agora</button></span></div>
</div></div></div>
<div class="savebar"><button class="btn" data-act="save-epg">Salvar</button></div>`;
  } else if (S.cfgTab === 'a') {
    const b = (v, t) => `<button class="seg${S.theme === v ? ' on' : ''}" data-act="theme" data-th="${v}" aria-pressed="${S.theme === v}">${t}</button>`;
    body = `<div class="cols"><div class="card"><h2>Tema</h2><div class="bd"><div class="kv"><span class="l">Aparência da página</span><span class="r"><span class="segs" role="group" aria-label="Tema">${b('auto', 'Sistema')}${b('light', 'Claro')}${b('dark', 'Escuro')}</span></span></div></div></div></div>`;
  } else {
    const opts = S.channels.map(ch => `<option value="${esc(ch.id)}">${esc(ch.nome)}${ch.numero ? ' ' + esc(ch.numero) : ''}</option>`).join('');
    body = `<div class="cols"><div class="col"><div id="hw-eq"></div><div id="hw-sig"></div></div><div class="col">
<div class="card"><h2>Aparelho</h2><div class="bd">
<div class="kv"><label class="l" for="c-oa">Abrir o app DTV+ na TV ao iniciar o servidor</label><span class="r"><input class="cb" type="checkbox" id="c-oa" data-act="open-on-start" ${c.open_app_on_start ? 'checked' : ''}></span></div>
<div class="kv"><span class="l">Forçar a abertura do app DTV+ agora</span><span class="r"><button class="btn sec" data-act="open-app">Abrir app DTV+</button></span></div>
<div class="kv"><span class="l">Reiniciar o aparelho (não é feito durante uma gravação)</span><span class="r"><button class="btn dng" data-act="reboot">Reiniciar aparelho</button></span></div></div></div>
<div class="card"><h2>Diagnóstico de sintonia</h2><div class="bd">
<div class="small" style="padding:8px 0">Sintoniza o canal agora e mostra cada passo do servidor.</div>
<div class="kv"><span class="l"><select class="in" id="tt-ch" style="width:100%" aria-label="Canal">${opts}</select></span><span class="r"><button class="btn" data-act="tune-test">Testar sintonia</button></span></div>
<div id="tt-out" role="status">${S.tuneOut}</div>
<div id="tt-recent"></div></div></div></div></div>`;
  }
  $('#view').innerHTML = `<div style="margin-bottom:14px"><h1 class="page-title">Configurações</h1></div><div class="tabs" role="tablist">${tabs}</div>${body}`;
  if (S.cfgTab === 'g') updateNamePreview();
  if (S.cfgTab === 'h') { renderHw(); renderTraces(); }
}
let nameTimer = 0;
async function updateNamePreview() {
  const f = $('#c-fn'); if (!f) return;
  try {
    const d = await api('nome-exemplo?formato=' + encodeURIComponent(f.value));
    if ($('#fn-prev')) $('#fn-prev').textContent = d.exemplo || '—';
    const er = $('#fn-err'); if (er) { er.hidden = !d.erro; er.textContent = d.erro; }
  } catch (e) { /* servidor parado */ }
}
// potência e qualidade vêm em %: barra + número. O SNR bruto vem em milésimos de decibel (21300 = 21,3 dB).
function meter(v) {
  const n = Number(v); if (v == null || !isFinite(n)) return '—';
  const p = Math.max(0, Math.min(100, n));
  return `<div class="meter" title="${p}%"><div class="bar6"><i style="width:${p}%"></i></div><span>${Math.round(p)}%</span></div>`;
}
function db(v) {
  const n = Number(v); if (v == null || !isFinite(n)) return '—';
  return (n / 1000).toFixed(1).replace('.', ',') + ' dB';
}
function renderHw() {
  const eq = $('#hw-eq'), sg = $('#hw-sig'); if (!eq) return;
  const h = S.hw; if (!h) { eq.innerHTML = '<div class="card"><div class="empty">Carregando…</div></div>'; return; }
  const l = h.link || {};
  const st = (ok, t) => `<span class="st ${ok ? 'ok' : 'warn'}" style="margin:0 6px 4px 0">${t}</span>`;
  const s = h.sinal || {}, pct = s.strengthPercent || [], q = s.quality || [], snr = s.snr || [];
  eq.innerHTML = `<div class="card"><h2>Equipamento</h2><div class="bd"><div style="padding:8px 0">${st(l.adb, 'adb')}${st(l.connected, 'TV conectada')}${st(l.forward, 'Porta ' + esc(h.api_port))}${st(l.api, 'App DTV+')}</div>
${l.message ? `<div class="small" style="padding-bottom:6px">${esc(l.message)}</div>` : ''}
<div class="kv"><span class="l">Endereço adb</span><span class="r">${esc(l.device || h.device || '—')}</span></div><div class="kv"><span class="l">API do player</span><span class="r">127.0.0.1:${esc(h.api_port)}</span></div>
<div class="kv"><span class="l">Sistema</span><span class="r">${esc(s.dttSystem || '—')}${s.dttFrequency ? ' · ' + esc(s.dttFrequency) + ' MHz' : ''}</span></div>
<div class="kv"><span class="l">Canal atual</span><span class="r">${esc((h.canal && h.canal.nome) || '—')}</span></div><div class="kv"><span class="l">Serviço</span><span class="r">${esc((h.canal && h.canal.id) || '—')}</span></div>
<div class="kv"><span class="l">MPD</span><span class="r" style="word-break:break-all;text-align:right">${esc((h.canal && h.canal.mpd) || '—')}</span></div>${h.erro ? `<div class="small" style="padding-top:6px">${esc(h.erro)}</div>` : ''}</div></div>`;
  sg.innerHTML = `<div class="card"><h2>Sinal</h2><div class="bd">${'demodLocked' in s ? `<div style="padding:8px 0">${st(s.demodLocked && s.rfLocked, s.demodLocked && s.rfLocked ? 'Demodulador e RF travados' : 'Sem travamento')}</div>` : ''}
<table class="t"><thead><tr><th></th><th>Polarização H</th><th>Polarização V</th></tr></thead><tbody>
<tr><td>Potência</td><td>${meter(pct[0])}</td><td>${meter(pct[1])}</td></tr><tr><td>Qualidade</td><td>${meter(q[0])}</td><td>${meter(q[1])}</td></tr><tr><td>SNR</td><td>${db(snr[0])}</td><td>${db(snr[1])}</td></tr></tbody></table>
<div class="small" style="padding-top:8px">PER ${esc(s.per ?? '—')} · BER ${esc(s.ber ?? '—')} · MER ${s.mer === -2147483648 ? 'indisponível' : esc(s.mer ?? '—')}</div></div></div>`;
}
function renderTraces() {
  const el = $('#tt-recent'); if (!el) return;
  el.innerHTML = S.traces.length ? `<div class="small" style="margin:12px 0 4px;font-weight:700">Últimas sintonias (do servidor e dos testes)</div>` + S.traces.map(t =>
    `<details class="dg"><summary>${hm(t.quando)} · ${esc(t.canal_nome)} · ${esc(t.nome)} · <span class="${t.ok ? '' : 'mu'}">${t.ok ? 'ok' : 'falhou'}</span></summary>${traceHtml(t.linhas)}</details>`).join('') : '';
}

// ───────────── modais ─────────────
function preview(f) {
  const a = minsOf(f.ini) - f.antes, b = minsOf(f.fim) + f.depois;
  const dur = (((b - a) % 1440) + 1440) % 1440 || 1440;
  const now = new Date(), nm = now.getHours() * 60 + now.getMinutes();
  const nowStart = f.data === localIso(now) && !f.dias.length && a <= nm && nm < b;
  if (nowStart) return `Grava agora até ${hmOf(b)} (${b - nm} min). O início já passou: a gravação começa assim que você salvar.`;
  return `Grava das ${hmOf(a)} às ${hmOf(b)} (${dur} min)` + (f.dias.length ? ', ' + f.dias.map(d => DIAS[d].toLowerCase()).join(', ') : '') + '.';
}
function formValues() {
  const m = $('#modal'), sel = $('#m-canal', m), opt = sel.options[sel.selectedIndex];
  return {
    nome: $('#m-nome', m).value.trim(), canal_id: sel.value, canal_nome: opt ? opt.dataset.nome : '', canal_numero: opt ? opt.dataset.num : '',
    data: $('#m-data', m).value, dias: [...m.querySelectorAll('.day input')].filter(i => i.checked).map(i => +i.value),
    antes: +$('#m-fi', m).value || 0, ini: $('#m-ini', m).value, fim: $('#m-fim', m).value, depois: +$('#m-ff', m).value || 0, ativo: $('#m-ativo', m).checked,
  };
}
function updatePreview() { const f = formValues(); try { $('#m-prev').textContent = preview(f); } catch (e) { $('#m-prev').textContent = ''; } }
function openEdit(sch) {
  const isNew = !sch.id;
  S.edit = { id: sch.id || '', epg_id: sch.epg_id || '' };
  const chs = [...S.channels];
  if (sch.canal_id && !chs.some(c => c.id === sch.canal_id)) chs.unshift({ id: sch.canal_id, nome: sch.canal_nome || sch.canal_id, numero: sch.canal_numero || '' });
  const sel = sch.canal_id || (chs[0] && chs[0].id) || '';
  $('#modal').innerHTML = `<div class="ov"><div class="dlg" role="dialog" aria-modal="true" aria-labelledby="m-t" style="max-width:760px">
<div class="hd"><h2 id="m-t">${isNew ? 'Novo agendamento' : 'Editar agendamento'}</h2><button class="x" data-act="close" aria-label="Fechar">×</button></div>
<div class="actv"><input class="tg" id="m-ativo" type="checkbox" role="switch" ${sch.ativo === false ? '' : 'checked'}><label for="m-ativo" style="font-weight:700">Ativo</label><span class="small">Desativado não grava, mas continua na lista.</span></div>
<div class="bd"><div id="m-err" class="err" role="alert" hidden></div>${S.channels.length ? '' : '<p class="hint">Sem a lista de canais da TV (TV desconectada?). Conecte a TV para escolher o canal.</p>'}
<div class="g2"><div><label class="lbl" for="m-canal">Canal</label><select class="in" id="m-canal">${chs.map(c => `<option value="${esc(c.id)}" data-nome="${esc(c.nome)}" data-num="${esc(c.numero || '')}"${c.id === sel ? ' selected' : ''}>${esc(c.nome)}${c.numero ? ' ' + esc(c.numero) : ''}</option>`).join('')}</select></div>
<div><label class="lbl" for="m-nome">Nome do programa</label><input class="in" id="m-nome" type="text" maxlength="120" value="${esc(sch.nome || '')}" placeholder="vai no nome do arquivo"></div></div>
<div class="g2"><div><label class="lbl" for="m-data">Data</label><input class="in" id="m-data" type="date" value="${esc(sch.data)}"></div>
<div><span class="lbl">Dias da semana</span><div style="display:flex;gap:4px">${DIAS.map((n, i) => `<label class="day"><input type="checkbox" value="${i}" ${(sch.dias || []).includes(i) ? 'checked' : ''}><span>${n}</span></label>`).join('')}</div></div></div>
<div class="g4"><div><label class="lbl" for="m-fi">Folga início</label><input class="in" id="m-fi" type="number" min="0" max="120" value="${sch.antes}"></div>
<div><label class="lbl" for="m-ini">Início</label><input class="in" id="m-ini" type="time" value="${esc(sch.ini)}"></div>
<div><label class="lbl" for="m-fim">Fim</label><input class="in" id="m-fim" type="time" value="${esc(sch.fim)}"></div>
<div><label class="lbl" for="m-ff">Folga fim</label><input class="in" id="m-ff" type="number" min="0" max="120" value="${sch.depois}"></div></div>
<p class="small" id="m-prev" style="margin:14px 0 0"></p></div>
<div class="ft">${isNew ? '' : '<button class="btn dng" data-act="del-edit">Excluir</button>'}<span style="flex:1"></span><button class="btn sec" data-act="close">Cancelar</button><button class="btn" data-act="save">${isNew ? 'Agendar' : 'Salvar'}</button></div></div></div>`;
  S.modal = 'edit';
  $('#modal').addEventListener('input', updatePreview);
  updatePreview();
  $('#m-nome').focus();
}
function newSchedule(prefill) {
  const now = new Date(), end = new Date(now.getTime() + 3600000);
  openEdit(Object.assign({ nome: '', canal_id: S.epgCh || '', data: localIso(now), dias: [], ini: `${pad(now.getHours())}:${pad(now.getMinutes())}`,
    fim: `${pad(end.getHours())}:${pad(end.getMinutes())}`, antes: S.config.folga_antes ?? 2, depois: S.config.folga_depois ?? 5, ativo: true }, prefill || {}));
}
const TRACK = { video: 'Vídeo VVC', enhancement: 'Camada LCEVC', lcevc: 'Camada LCEVC', audio: 'Áudio MPEG-H', subtitle: 'Legenda' };
function renderStatusModal() {
  if (S.modal !== 'status') return;
  const r = (S.status ? S.status.runs : []).find(x => x.id === S.statusRun);
  if (!r) { $('#modal').innerHTML = `<div class="ov"><div class="dlg" role="dialog" aria-modal="true" style="max-width:520px"><div class="hd"><h2>Gravação encerrada</h2><button class="x" data-act="close" aria-label="Fechar">×</button></div><div class="bd"><p>Essa gravação já terminou. O resultado está em “Gravações”.</p></div></div></div>`; return; }
  const l = r.live || {}, el = l.elapsed || 0, pct = r.planned_s ? Math.min(100, Math.round(100 * el / r.planned_s)) : 0;
  const tracks = (l.tracks || []).map(t => `<tr><td>${esc(TRACK[t.kind] || t.kind)}</td><td>${t.done} / ${t.seen}</td><td>${(t.speed / 1e6).toFixed(2).replace('.', ',')} MB/s</td><td><span class="st ${t.state === 'ok' || t.state === 'running' ? 'ok' : 'warn'}">${esc(t.state)}</span></td></tr>`).join('');
  $('#modal').innerHTML = `<div class="ov"><div class="dlg" role="dialog" aria-modal="true" aria-labelledby="s-t" style="max-width:680px">
<div class="hd"><div><h2 id="s-t">${esc(r.nome)}</h2><div class="small">${esc(r.canal_nome)}</div></div><div style="display:flex;align-items:center;gap:10px"><span class="st rec">${r.state === 'packaging' ? 'Empacotando' : 'Gravando'}</span><button class="x" data-act="close" aria-label="Fechar">×</button></div></div>
<div class="bd"><div class="k4"><div><span class="l">Gravado</span><b>${hms(l.recorded)}</b></div><div><span class="l">Restante</span><b>${hms(Math.max(0, r.planned_s - el))}</b></div>
<div><span class="l">Início real</span><b>${hm(r.started_at) || '—'}</b></div><div><span class="l">Fim previsto</span><b>${hm(r.rec_end)}</b></div></div>
<div class="bar6" style="margin:16px 0 6px" role="img" aria-label="${pct}% gravado"><i style="width:${pct}%"></i></div>
<div class="small" style="display:flex;justify-content:space-between;margin-bottom:14px"><span>${pct}% de ${hms(r.planned_s)}</span><span>Erros consecutivos: ${l.errors ?? 0}</span></div>
${tracks ? `<table class="t"><thead><tr><th>Trilha</th><th>Segmentos</th><th>Velocidade</th><th>Estado</th></tr></thead><tbody>${tracks}</tbody></table>` : ''}
<p class="small" style="margin:14px 0 0">Pasta: ${esc(S.status.save_dir)}</p></div>
<div class="ft">${r.state === 'recording' ? `<span style="flex:1"></span><button class="btn dng" data-act="stop" data-run="${r.id}">Parar e empacotar</button>` : ''}</div></div></div>`;
}
// detalhes de um programa do EPG: tudo o que a TV informa, com a logo do canal
const TECH_KEY = /(^|[a-z])(id|ids|uid|guid|crid|uri|url|link|href|icon|image|logo|service|flag|hash|key|token)$|^id|service|crid|uri|url/i;
const humanKey = k => cap(String(k).replace(/([a-z0-9])([A-Z])/g, '$1 $2').replace(/[_-]+/g, ' ').toLowerCase());
const showVal = v => (typeof v === 'boolean' ? (v ? 'sim' : 'não') : typeof v === 'object' ? JSON.stringify(v) : String(v));
function infoRows(obj) {
  return Object.entries(obj || {}).map(([k, v]) => `<tr><td class="l">${esc(humanKey(k))}</td><td>${esc(showVal(v))}</td></tr>`).join('');
}
function renderProgramModal(p) {
  const ch = S.channels.find(c => c.id === S.epgCh) || {};
  const inicial = esc((ch.nome || '?').trim().slice(0, 2).toUpperCase());
  const logo = ch.logo ? `<img class="chlogo" src="/api/logo?canal=${encodeURIComponent(S.epgCh)}" alt="" onerror="this.outerHTML='<span class=&quot;chlogo ph&quot;>${inicial}</span>'">` : `<span class="chlogo ph">${inicial}</span>`;
  const estado = p.estado === 'rec' ? '<span class="st rec">Gravando</span>' : p.estado === 'sch' ? '<span class="st sch">Agendado</span>' : '<span class="small">Não agendado</span>';
  const [yy, mm, dd] = p.ini.slice(0, 10).split('-').map(Number), dia = `${DIAS_LONGO[new Date(yy, mm - 1, dd).getDay()].slice(0, 3)}, ${pad(dd)}/${pad(mm)}`;
  const rows = infoRows(Object.fromEntries(Object.entries(p.extra || {}).filter(([k, v]) => !TECH_KEY.test(k) && !/^(https?|file|bcast|urn):/i.test(String(v)))));
  $('#modal').innerHTML = `<div class="ov"><div class="dlg" role="dialog" aria-modal="true" aria-labelledby="p-t" style="max-width:680px">
<div class="hd"><div style="display:flex;align-items:center;gap:14px;min-width:0">${logo}<div style="min-width:0"><h2 id="p-t">${esc(p.nome)}${rating(p.classificacao)}</h2><div class="small">${esc(ch.nome || '')}${ch.numero ? ' · ' + esc(ch.numero) : ''}</div></div></div><button class="x" data-act="close" aria-label="Fechar">×</button></div>
<div class="bd"><div class="k4"><div><span class="l">Dia</span><b>${esc(dia)}</b></div><div><span class="l">Início</span><b>${hm(p.ini)}</b></div><div><span class="l">Fim</span><b>${hm(p.fim)}</b></div><div><span class="l">Duração</span><b>${p.duracao_min} min</b></div></div>
<div style="margin:14px 0 4px">${estado}</div>
<h3 style="margin:16px 0 6px;font-size:13px;text-transform:uppercase;letter-spacing:.5px;color:var(--mu)">Sinopse</h3>
<p class="sinopse">${p.sinopse ? esc(p.sinopse) : '<span class="small">A TV não enviou sinopse para este programa.</span>'}</p>
${rows ? `<h3 style="margin:16px 0 6px;font-size:13px;text-transform:uppercase;letter-spacing:.5px;color:var(--mu)">Mais detalhes</h3>
<table class="t info"><tbody>${rows}</tbody></table>` : ''}</div>
<div class="ft"><span style="flex:1"></span>${p.estado ? '' : `<button class="btn" data-act="epg-rec-m">Gravar</button>`}<button class="btn sec" data-act="close">Fechar</button></div></div></div>`;
  S.modal = 'program'; S.progModal = p;
}
function closeModal() { S.modal = null; $('#modal').innerHTML = ''; }

// ───────────── dados e ciclo ─────────────
async function loadSchedules() { const d = await api('schedules'); if (changed('sch', d)) { S.schedules = d; if (S.view === 'a') renderAgend(); } }
async function loadHistory() { const d = await api('history'); if (changed('his', d)) { S.history = d; if (S.view === 'g') renderGrav(); } }
async function loadConfig() { S.config = await api('config'); }
async function loadChannels() {
  try {
    S.channels = await api('channels'); S.chError = '';
    if (!S.epgCh && S.channels[0]) {            // a EPG abre no canal que a TV está exibindo; senão, no primeiro
      let cur = '';
      try { const h = await api('hardware'); cur = (h.canal && h.canal.id) || ''; } catch (e) { /* sem canal atual */ }
      S.epgCh = S.channels.some(c => c.id === cur) ? cur : S.channels[0].id;
    }
  } catch (e) { S.chError = 'Sem a lista de canais: ' + e.message; }
}
async function loadEpg() {
  if (!S.epgCh) { S.epg = null; return; }
  try { S.epg = await api('epg?canal=' + encodeURIComponent(S.epgCh)); S.epgError = ''; } catch (e) { S.epg = null; S.epgError = 'EPG indisponível: ' + e.message; }
}
async function loadHw() {
  try { S.hw = await api('hardware'); } catch (e) { S.hw = { erro: e.message, link: {} }; }
  try { S.traces = await api('tv/traces'); } catch (e) { /* sem lista */ }
  if (S.view === 'c' && S.cfgTab === 'h') { renderHw(); if (!$('#tt-recent details[open]')) renderTraces(); }
}
async function show(view) {
  S.view = view; localStorage.setItem('dtv_view', view); renderNav(); closeModal();
  if (view === 'a') { renderAgend(); loadSchedules().catch(() => {}); }
  else if (view === 'g') { renderGrav(); loadHistory().catch(() => {}); }
  else if (view === 'e') { await loadChannels(); renderEpg(); await loadEpg(); if (S.view === 'e') renderEpg(); }
  else { await loadConfig().catch(() => {}); if (!S.channels.length) await loadChannels(); renderCfg(); if (S.cfgTab === 'h') loadHw(); }
}
let tickN = 0;
async function tick() {
  tickN++;
  try {
    const st = await api('status'); const first = !S.status; S.status = st;
    renderPills();
    const sig = st.runs.map(r => r.id + r.state).join();
    if (first || sig !== S.sig.runs) { S.sig.runs = sig; await loadSchedules(); if (S.view === 'g') await loadHistory(); }
    if (S.view === 'a') renderBanner();
    if (S.modal === 'status') renderStatusModal();
    if (tickN % 5 === 0) { if (S.view === 'a') await loadSchedules(); if (S.view === 'g') await loadHistory(); }
    if (tickN % 5 === 0 && S.view === 'e' && S.modal !== 'edit') { await loadEpg(); renderEpg(); }
    if (tickN % 2 === 0 && S.view === 'c' && S.cfgTab === 'h') await loadHw();
  } catch (e) { S.status = null; renderPills(); }
}

// ───────────── eventos ─────────────
async function saveConfig(changes, msg) {
  try { S.config = await api('config', 'PUT', changes); toast(msg || 'Salvo.'); return true; } catch (e) { toast(e.message); return false; }
}
document.addEventListener('click', async ev => {
  const b = ev.target.closest('[data-act]'); if (!b || b.tagName === 'INPUT') return;
  const act = b.dataset.act, id = b.dataset.id;
  try {
    if (act === 'nav') return show(b.dataset.v);
    if (act === 'cfgtab') { S.cfgTab = b.dataset.t; renderCfg(); if (S.cfgTab === 'h') loadHw(); return; }
    if (act === 'new') { if (!S.channels.length) await loadChannels(); return newSchedule(); }
    if (act === 'edit') { const r = S.schedules.find(x => x.id === id); if (!S.channels.length) await loadChannels(); return r && openEdit(r); }
    if (act === 'status') { S.modal = 'status'; S.statusRun = b.dataset.run || (S.schedules.find(x => x.id === id) || {}).run_id; return renderStatusModal(); }
    if (act === 'close') return closeModal();
    if (act === 'del' || act === 'del-edit') {
      const sid = act === 'del' ? id : S.edit.id;
      const r = S.schedules.find(x => x.id === sid);
      if (!confirm(`Excluir o agendamento “${r ? r.nome : ''}”?`)) return;
      await api('schedules/' + sid, 'DELETE'); closeModal(); return loadSchedules();
    }
    if (act === 'save') {
      const f = formValues(); const err = $('#m-err'); err.hidden = true;
      try { await api(S.edit.id ? 'schedules/' + S.edit.id : 'schedules', S.edit.id ? 'PUT' : 'POST', S.edit.epg_id ? Object.assign(f, { epg_id: S.edit.epg_id }) : f); }
      catch (e) { err.textContent = e.message; err.hidden = false; return; }
      closeModal(); await loadSchedules(); await tick(); return;
    }
    if (act === 'stop') {
      const r = await api(`runs/${b.dataset.run}/stop`, 'POST', {});
      toast(r.desativado ? 'Parando e empacotando. O agendamento ficou desativado até o fim do horário.' : 'Parando e empacotando…');
      closeModal(); return tick();
    }
    if (act === 'epg-ch') { S.epgCh = id; await loadEpg(); return renderEpg(); }
    if (act === 'epg-day') {
      const d = b.dataset.day; S.collapsed.has(d) ? S.collapsed.delete(d) : S.collapsed.add(d);
      localStorage.setItem('dtv_epg_collapsed', JSON.stringify([...S.collapsed])); return renderEpg();
    }
    if (act === 'epg-refresh') { toast('Buscando o EPG na TV…'); await api('epg/refresh', 'POST', {}); await loadEpg(); await tick(); if (S.view === 'e') renderEpg(); else if (S.view === 'c') renderCfg(); return toast('EPG atualizado.'); }
    if (act === 'epg-info') { const p = S.epg && S.epg.programas[+b.dataset.i]; return p && renderProgramModal(p); }
    if (act === 'epg-rec' || act === 'epg-rec-m') {
      closeModal();
      const p = act === 'epg-rec-m' ? S.progModal : S.epg.programas[+b.dataset.i], ch = S.channels.find(c => c.id === S.epgCh);
      return newSchedule({ nome: p.nome, canal_id: S.epgCh, canal_nome: ch ? ch.nome : '', canal_numero: ch ? ch.numero : '', data: p.ini.slice(0, 10), ini: hm(p.ini), fim: hm(p.fim), epg_id: p.id });
    }
    if (act === 'save-rec') {
      const ok = await saveConfig({ folga_antes: +$('#c-fi').value || 0, folga_depois: +$('#c-ff').value || 0, file_name: $('#c-fn').value.trim(), save_dir: $('#c-sd').value.trim() }, 'Configurações salvas.');
      if (ok) renderCfg(); return;
    }
    if (act === 'save-epg') { const ok = await saveConfig({ epg_horas: +$('#c-eh').value || 0 }, 'Período do EPG salvo.'); if (ok) renderCfg(); return; }
    if (act === 'token') { const f = $('#c-fn'), t = `{${b.dataset.t}}`, a = f.selectionStart ?? f.value.length, z = f.selectionEnd ?? a; f.value = f.value.slice(0, a) + t + f.value.slice(z); f.focus(); f.setSelectionRange(a + t.length, a + t.length); return updateNamePreview(); }
    if (act === 'fn-default') { $('#c-fn').value = DEFAULT_NAME; return updateNamePreview(); }
    if (act === 'verify') {
      const r = await api('history/verify', 'POST', {});
      S.verifyOut = `${r.verificadas} gravação(ões) conferida(s); ${r.sem_arquivo} removida(s) porque o arquivo não existe mais e ${r.orfas} órfã(s) sem arquivo (falhas, interrompidas…).`;
      $('#verify-out').textContent = S.verifyOut; S.sig.his = ''; return loadHistory();
    }
    if (act === 'theme') { S.theme = b.dataset.th; localStorage.setItem('dtv_theme', S.theme); applyTheme(); return renderCfg(); }
    if (act === 'open-app') { b.disabled = true; toast('Abrindo o app DTV+ na TV…'); try { await api('tv/open-app', 'POST', {}); toast('App DTV+ aberto.'); } finally { b.disabled = false; } return loadHw(); }
    if (act === 'reboot') {
      if (!confirm('Reiniciar o aparelho agora (adb reboot)? Ele fica indisponível por alguns minutos.')) return;
      await api('tv/reboot', 'POST', {}); return toast('Comando enviado. A TV reinicia e o servidor reconecta sozinho.');
    }
    if (act === 'tune-test') {
      const out = $('#tt-out'); b.disabled = true; out.innerHTML = '<p class="small">Sintonizando… pode levar até cerca de 40 s.</p>';
      try { const r = await api('tv/tune-test', 'POST', { canal_id: $('#tt-ch').value });
        S.tuneOut = `<p style="margin:10px 0 0"><span class="st ${r.ok ? 'ok' : 'err'}">${r.ok ? 'Sintonizou e o MPD responde' : 'Falhou'}</span> ${esc(r.mensagem)}</p>${traceHtml(r.linhas)}`; out.innerHTML = S.tuneOut; }
      finally { b.disabled = false; } return loadHw();
    }
  } catch (e) { toast(e.message); }
});
document.addEventListener('change', async ev => {
  const t = ev.target, a = t.dataset && t.dataset.act;
  if (a === 'toggle') {
    try { await api(`schedules/${t.dataset.id}/active`, 'POST', { ativo: t.checked }); S.sig.sch = ''; await loadSchedules(); }
    catch (e) { t.checked = !t.checked; toast(e.message); }
  } else if (a === 'open-on-start') {
    if (!(await saveConfig({ open_app_on_start: t.checked }, t.checked ? 'O app será aberto ao iniciar o servidor.' : 'O app não será mais aberto ao iniciar.'))) t.checked = !t.checked;
  }
});
document.addEventListener('input', ev => { if (ev.target.id === 'c-fn') { clearTimeout(nameTimer); nameTimer = setTimeout(updateNamePreview, 250); } });
document.addEventListener('keydown', ev => { if (ev.key === 'Escape' && S.modal) closeModal(); });
let ovDown = false;            // o clique começa e termina fora da caixa (arrastar para selecionar texto não fecha)
document.addEventListener('mousedown', ev => { ovDown = ev.target.classList && ev.target.classList.contains('ov'); });
document.addEventListener('click', ev => { if (ovDown && ev.target.classList && ev.target.classList.contains('ov') && S.modal) closeModal(); ovDown = false; });

applyTheme(); renderNav(); renderPills();
loadConfig().catch(() => {}).then(() => show(S.view));
loadChannels();
setInterval(tick, 2000); tick();
