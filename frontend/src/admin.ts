import './style.css'
import './admin.css'
import { formatDuration, type Book, type WebLinks } from './api'

// ---------- Types (miroir de l'API /api/admin) ----------
interface LinkProfile {
  key: string
  label: string
  icon: string
  enabled: boolean
  order: number
  queries: string[]
  mode: 'all' | 'fallback'
  language: string
  categories: string
  engines: string
  max_results: number
  prefer_domains: string[]
  exclude_domains: string[]
  only_domains: string[]
  min_duration: number
  require_duration: boolean
}

interface LicenseInfo {
  key: string
  label: string
  description: string
  enabled: boolean
  markers: string[]
  custom: boolean
}

interface SeenLicense {
  license: string | null
  count: number
  key: string | null
  allowed: boolean
  reason: string | null
  example: string | null
}

interface LicensesAdmin {
  licenses: LicenseInfo[]
  seen: SeenLicense[]
  require_license: boolean
}

interface AdminInfo {
  fields: Record<string, string>
  searxng: boolean
}

const API_URL = (import.meta.env.VITE_API_URL ?? '').replace(/\/$/, '')
const TOKEN_KEY = 'getbook:admin'

const $ = <T extends HTMLElement>(sel: string) => document.querySelector<T>(sel)!
const loginView = $<HTMLElement>('#login-view')
const adminView = $<HTMLElement>('#admin-view')
const loginForm = $<HTMLFormElement>('#login-form')
const passwordInput = $<HTMLInputElement>('#password')
const loginError = $<HTMLParagraphElement>('#login-error')
const logoutBtn = $<HTMLButtonElement>('#logout')
const list = $<HTMLUListElement>('#profile-list')
const editor = $<HTMLElement>('#editor')
const newBtn = $<HTMLButtonElement>('#new-profile')
const licensesBtn = $<HTMLButtonElement>('#licenses-btn')
const licensesSummary = $<HTMLElement>('#licenses-summary')

type Child = Node | string | null | undefined | false
function el<K extends keyof HTMLElementTagNameMap>(
  tag: K, props: Partial<HTMLElementTagNameMap[K]> = {}, ...children: Child[]
): HTMLElementTagNameMap[K] {
  const node = Object.assign(document.createElement(tag), props)
  node.append(...children.filter((c): c is Node | string => !!c))
  return node
}

// ---------- API ----------
class HttpError extends Error {
  constructor(public status: number, message: string) {
    super(message)
  }
}

async function api<T>(method: string, path: string, body?: unknown): Promise<T> {
  const res = await fetch(`${API_URL}/api/admin${path}`, {
    method,
    headers: {
      Authorization: `Bearer ${sessionStorage.getItem(TOKEN_KEY) ?? ''}`,
      ...(body ? { 'Content-Type': 'application/json' } : {}),
    },
    body: body ? JSON.stringify(body) : undefined,
  })
  if (res.status === 401) {
    showLogin('Session expirée ou mot de passe incorrect.')
    throw new HttpError(401, 'Non autorisé')
  }
  if (!res.ok) {
    let msg = `Erreur ${res.status}`
    try {
      const data = await res.json()
      msg = typeof data.detail === 'string'
        ? data.detail
        : (data.detail ?? []).map((d: { loc: string[]; msg: string }) =>
          `${d.loc.slice(1).join('.')} : ${d.msg.replace(/^Value error, /, '')}`).join(' — ')
    } catch { /* corps non JSON */ }
    throw new HttpError(res.status, msg)
  }
  return res.status === 204 ? (undefined as T) : res.json()
}

// ---------- Connexion ----------
function showLogin(error = '') {
  adminView.hidden = true
  logoutBtn.hidden = true
  loginView.hidden = false
  loginError.textContent = error
  passwordInput.focus()
}

loginForm.addEventListener('submit', async (e) => {
  e.preventDefault()
  sessionStorage.setItem(TOKEN_KEY, passwordInput.value)
  loginError.textContent = 'Connexion…'
  try {
    await start()
  } catch (err) {
    if (err instanceof HttpError && err.status === 503) loginError.textContent = err.message
    else if (!(err instanceof HttpError && err.status === 401)) loginError.textContent = String(err)
  }
})

logoutBtn.addEventListener('click', () => {
  sessionStorage.removeItem(TOKEN_KEY)
  showLogin()
})

// ---------- État ----------
let info: AdminInfo = { fields: {}, searxng: false }
let profiles: LinkProfile[] = []
let licenses: LicensesAdmin = { licenses: [], seen: [], require_license: false }
// pseudo-sélection : page des licences (impossible comme clé de type)
const LICENSES_PAGE = '@licenses'
// clé du type édité ('' = nouveau), gardée au rechargement de la page
const SELECTED_KEY = 'getbook:admin-selected'
let selected: string | null = sessionStorage.getItem(SELECTED_KEY)

const EMPTY: LinkProfile = {
  key: '', label: '', icon: '🔎', enabled: true, order: 10, queries: ['"{title}" {author} '],
  mode: 'all', language: 'auto', categories: 'general', engines: '', max_results: 15,
  prefer_domains: [], exclude_domains: [], only_domains: [], min_duration: 0, require_duration: false,
}

async function start() {
  ;[info, profiles, licenses] = await Promise.all([
    api<AdminInfo>('GET', '/info'), api<LinkProfile[]>('GET', '/profiles'), api<LicensesAdmin>('GET', '/licenses')])
  loginView.hidden = true
  adminView.hidden = false
  logoutBtn.hidden = !sessionStorage.getItem(TOKEN_KEY) // connexion par compte : déconnexion dans l'app
  passwordInput.value = ''
  loginError.textContent = ''
  if (selected === null || (selected && selected !== LICENSES_PAGE && !profiles.some((p) => p.key === selected))) {
    selected = profiles[0]?.key ?? ''
  }
  sessionStorage.setItem(SELECTED_KEY, selected)
  renderList()
  renderEditor()
}

newBtn.addEventListener('click', () => {
  selected = ''
  renderList()
  renderEditor()
})

licensesBtn.addEventListener('click', () => {
  selected = LICENSES_PAGE
  sessionStorage.setItem(SELECTED_KEY, selected)
  renderList()
  renderEditor()
})

function renderList() {
  licensesBtn.className = selected === LICENSES_PAGE ? 'active' : ''
  const on = licenses.licenses.filter((l) => l.enabled).length
  licensesSummary.textContent = licenses.require_license
    ? `${on} / ${licenses.licenses.length} acceptée(s)`
    : 'sans restriction'
  list.replaceChildren(...profiles.map((p) => {
    const btn = el('button', { type: 'button', className: p.key === selected ? 'active' : '' },
      el('span', {}, `${p.icon} ${p.label}`.trim()),
      el('small', {}, p.enabled ? `${p.queries.length} requête(s)` : 'désactivé'))
    btn.addEventListener('click', () => {
      selected = p.key
      sessionStorage.setItem(SELECTED_KEY, selected)
      renderList()
      renderEditor()
    })
    return el('li', {}, btn)
  }))
}

// ---------- Éditeur ----------
function field(label: string, input: HTMLElement, hint?: string): HTMLElement {
  return el('label', { className: 'field' }, el('span', {}, label), input, hint && el('small', {}, hint))
}

function renderEditor() {
  if (selected === LICENSES_PAGE) return editor.replaceChildren(licensesPanel())
  const isNew = selected === ''
  const p: LinkProfile = structuredClone(isNew ? EMPTY : profiles.find((x) => x.key === selected) ?? EMPTY)

  const key = el('input', { value: p.key, required: true, pattern: '[a-z0-9][a-z0-9\\-]{0,30}', placeholder: 'ex. bd' })
  if (!isNew) key.readOnly = true
  const label = el('input', { value: p.label, required: true, maxLength: 40, placeholder: 'ex. BD numérique' })
  const icon = el('input', { value: p.icon, maxLength: 8, className: 'narrow' })
  const order = el('input', { type: 'number', value: String(p.order), className: 'narrow' })
  const enabled = el('input', { type: 'checkbox', checked: p.enabled })
  const queries = el('textarea', { value: p.queries.join('\n'), rows: 5, spellcheck: false })
  const mode = el('select', {},
    el('option', { value: 'all', selected: p.mode === 'all' }, 'Toutes les requêtes (résultats fusionnés)'),
    el('option', { value: 'fallback', selected: p.mode === 'fallback' }, "L'une après l'autre, jusqu'à trouver"))
  const language = el('input', { value: p.language, className: 'narrow', maxLength: 5 })
  const categories = el('input', { value: p.categories })
  const engines = el('input', { value: p.engines, placeholder: 'vide = moteurs par défaut' })
  const maxResults = el('input', { type: 'number', value: String(p.max_results), min: '1', max: '50', className: 'narrow' })
  const prefer = el('textarea', { value: p.prefer_domains.join('\n'), rows: 4, spellcheck: false })
  const exclude = el('textarea', { value: p.exclude_domains.join('\n'), rows: 4, spellcheck: false })
  const only = el('textarea', { value: p.only_domains.join('\n'), rows: 4, spellcheck: false })
  // Sites de vidéos / audio : la recherche web « general » ne les renvoie presque jamais
  const MEDIA_SITES: Record<string, string> = {
    'youtube.com': 'videos', 'dailymotion.com': 'videos', 'vimeo.com': 'videos', 'tiktok.com': 'videos',
    'soundcloud.com': 'music', 'deezer.com': 'music', 'spotify.com': 'music', 'bandcamp.com': 'music',
  }
  const siteHint = el('p', { className: 'warning', hidden: true })
  const checkSites = () => {
    const cats = categories.value.split(',').map((c) => c.trim())
    const missing = [...new Set([...lines(only), ...lines(prefer)].map((d) => d.replace(/^https?:\/\/(www\.)?/, '').split('/')[0])
      .filter((d) => MEDIA_SITES[d] && !cats.includes(MEDIA_SITES[d])).map((d) => MEDIA_SITES[d]))]
    siteHint.hidden = !missing.length
    siteHint.textContent = `Ces sites ne sortent presque jamais d'une recherche « general » : ajoute la catégorie ` +
      `${missing.map((c) => `« ${c} »`).join(' et ')} dans les options SearXNG (ex. general,${missing.join(',')}).`
  }
  for (const input of [only, prefer, categories]) input.addEventListener('input', checkSites)
  const minDuration = el('input', { type: 'number', value: String(p.min_duration), min: '0', max: '6000', className: 'narrow' })
  const requireDuration = el('input', { type: 'checkbox', checked: p.require_duration })

  // insertion d'une variable à la position du curseur dans les requêtes
  const chips = el('div', { className: 'chips' }, ...Object.entries(info.fields).map(([name, desc]) => {
    const chip = el('button', { type: 'button', className: 'chip', title: desc }, `{${name}}`)
    chip.addEventListener('click', () => {
      const pos = queries.selectionStart ?? queries.value.length
      queries.setRangeText(`{${name}}`, pos, queries.selectionEnd ?? pos, 'end')
      queries.focus()
    })
    return chip
  }))

  const lines = (t: HTMLTextAreaElement) => t.value.split('\n').map((l) => l.trim()).filter(Boolean)
  const read = (): LinkProfile => ({
    key: key.value.trim(), label: label.value.trim(), icon: icon.value.trim(), enabled: enabled.checked,
    order: Number(order.value) || 0, queries: lines(queries), mode: mode.value as LinkProfile['mode'],
    language: language.value.trim() || 'auto', categories: categories.value.trim() || 'general',
    engines: engines.value.trim(), max_results: Number(maxResults.value) || 15,
    prefer_domains: lines(prefer), exclude_domains: lines(exclude), only_domains: lines(only),
    min_duration: Math.max(0, Math.round(Number(minDuration.value) || 0)),
    require_duration: requireDuration.checked,
  })

  const status = el('p', { className: 'status', role: 'status' })
  const form = el('form', { className: 'profile-form' })
  const saveBtn = el('button', { type: 'submit' }, isNew ? 'Créer' : 'Enregistrer')
  const deleteBtn = !isNew && el('button', { type: 'button', className: 'danger' }, 'Supprimer')

  form.addEventListener('submit', async (e) => {
    e.preventDefault()
    const data = read()
    status.textContent = 'Enregistrement…'
    status.className = 'status'
    try {
      if (isNew && profiles.some((x) => x.key === data.key)) throw new Error(`Le type « ${data.key} » existe déjà.`)
      await api('PUT', `/profiles/${encodeURIComponent(data.key)}`, data)
      selected = data.key
      await start()
      flash('Enregistré ✓ — les boutons de la page livre sont à jour.')
    } catch (err) {
      status.textContent = err instanceof Error ? err.message : String(err)
      status.className = 'status error'
    }
  })
  if (deleteBtn) deleteBtn.addEventListener('click', async () => {
    if (!confirm(`Supprimer le type « ${p.label} » ? Le bouton disparaîtra de la page livre.`)) return
    try {
      await api('DELETE', `/profiles/${encodeURIComponent(p.key)}`)
      selected = null
      await start()
      flash('Type supprimé.')
    } catch (err) {
      status.textContent = err instanceof Error ? err.message : String(err)
      status.className = 'status error'
    }
  })

  form.append(...([
    el('h2', {}, isNew ? 'Nouveau type de recherche'
      : el('span', { className: 'editing' }, 'Réglages du type ', el('strong', {}, `${p.icon} ${p.label}`.trim()))),
    !info.searxng && el('p', { className: 'warning' }, "SearXNG n'est pas configuré (SEARXNG_URL) : les boutons ne s'affichent pas dans l'app."),
    el('div', { className: 'row' },
      field('Libellé du bouton', label),
      field('Icône', icon),
      field('Identifiant', key, isNew ? 'minuscules, chiffres, tirets' : 'non modifiable'),
      field('Ordre', order),
      el('label', { className: 'field checkbox' }, enabled, el('span', {}, 'Actif'))),
    el('fieldset', {},
      el('legend', {}, 'Requêtes'),
      field('Une requête par ligne (mots-clés libres + variables)', queries,
        'Guillemets = expression exacte. Une variable vide est ignorée.'),
      chips,
      field('Exécution', mode)),
    el('fieldset', {},
      el('legend', {}, 'Options SearXNG'),
      el('div', { className: 'row' },
        field('Langue', language, 'auto = langue de l\'app, ou fr, en…'),
        field('Catégories', categories, 'ex. general, videos'),
        field('Moteurs', engines, 'ex. duckduckgo,bing,qwant'),
        field('Résultats max', maxResults))),
    el('fieldset', {},
      el('legend', {}, 'Sites'),
      el('div', { className: 'row' },
        field('Sites autorisés uniquement', only, 'vide = tous les sites ; sinon seuls ceux-ci sont affichés'),
        field('Sites mis en avant (dans cet ordre)', prefer, 'un domaine par ligne, ex. audible.fr'),
        field('Sites exclus', exclude, 'un domaine par ligne ; les sites pirates sont toujours exclus')),
      siteHint),
    el('fieldset', {},
      el('legend', {}, 'Durée'),
      el('div', { className: 'row' },
        field('Minimum (min)', minDuration, '0 = aucun filtre'),
        el('label', { className: 'field checkbox' }, requireDuration,
          el('span', {}, 'Masquer aussi les résultats de durée inconnue'))),
      el('small', { className: 'muted' },
        "Un résultat plus court n'est pas affiché (extraits, bandes-annonces…). La durée vient des vidéos " +
        '(catégorie « videos ») ou du texte de la page (« Durée : 11 h 02 min »). 600 = 10 h.')),
    el('div', { className: 'actions' }, saveBtn, deleteBtn),
    status,
    testPanel(read),
  ] as Child[]).filter((c): c is Node => !!c))
  editor.replaceChildren(form)
  checkSites()
}

function flash(message: string) {
  const s = editor.querySelector<HTMLElement>('.status')
  if (s) {
    s.textContent = message
    s.className = 'status ok'
  }
}

// ---------- Licences de téléchargement ----------
const splitLines = (t: HTMLTextAreaElement) => t.value.split('\n').map((m) => m.trim()).filter(Boolean)

// identifiant d'une licence ajoutée, tiré de son nom (ex. « GNU FDL 1.3 » → gnu-fdl-1-3)
function licenseKey(label: string, taken: Set<string>): string {
  const base = label.normalize('NFD').replace(/[\u0300-\u036f]/g, '').toLowerCase()
    .replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 24) || 'licence'
  let key = base
  for (let i = 2; taken.has(key); i++) key = `${base}-${i}`
  taken.add(key)
  return key
}

function licensesPanel(): HTMLElement {
  const builtin = licenses.licenses.filter((l) => !l.custom).map((l) => {
    const enabled = el('input', { type: 'checkbox', checked: l.enabled })
    const markers = el('textarea', { value: l.markers.join('\n'), rows: 2, spellcheck: false,
      placeholder: 'synonymes, un par ligne (facultatif)' })
    const row = el('tr', {},
      el('td', {}, el('label', { className: 'field checkbox' }, enabled,
        el('span', {}, el('strong', {}, l.label), el('br'), el('small', {}, l.description)))),
      el('td', {}, markers))
    return { row, read: () => ({ key: l.key, enabled: enabled.checked, markers: splitLines(markers) }) }
  })

  // licences ajoutées : nom, description, textes de reconnaissance, suppression
  type CustomRow = { row: HTMLElement; read: () => object | null }
  const customBody = el('tbody', {})
  const customRows: CustomRow[] = []
  const customEmpty = el('p', { className: 'muted' }, 'Aucune licence ajoutée.')
  const addCustom = (l?: LicenseInfo) => {
    const enabled = el('input', { type: 'checkbox', checked: l?.enabled ?? true, title: 'Acceptée' })
    const label = el('input', { value: l?.label ?? '', maxLength: 60, placeholder: 'ex. GNU FDL', required: true })
    const description = el('input', { value: l?.description ?? '', maxLength: 200, placeholder: 'description (facultatif)' })
    const markers = el('textarea', { value: l?.markers.join('\n') ?? '', rows: 2, spellcheck: false, required: true,
      placeholder: 'textes qui la désignent, un par ligne\nex. gnu free documentation license' })
    const remove = el('button', { type: 'button', className: 'danger small', title: 'Supprimer' }, 'Supprimer')
    const entry: CustomRow = {
      row: el('tr', {},
        el('td', {}, el('div', { className: 'custom-license' },
          el('label', { className: 'field checkbox' }, enabled, el('span', {}, 'Acceptée')),
          label, description)),
        el('td', {}, markers, remove)),
      read: () => ({ key: l?.key ?? '', custom: true, enabled: enabled.checked, label: label.value.trim(),
        description: description.value.trim(), markers: splitLines(markers) }),
    }
    remove.addEventListener('click', () => {
      customRows.splice(customRows.indexOf(entry), 1)
      entry.row.remove()
      customEmpty.hidden = customRows.length > 0
    })
    customRows.push(entry)
    customBody.append(entry.row)
    customEmpty.hidden = true
    if (!l) label.focus()
  }
  licenses.licenses.filter((l) => l.custom).forEach((l) => addCustom(l))
  customEmpty.hidden = customRows.length > 0
  const addBtn = el('button', { type: 'button', className: 'secondary' }, '+ Ajouter une licence')
  addBtn.addEventListener('click', () => addCustom())

  const readRules = () => {
    const taken = new Set(licenses.licenses.filter((l) => !l.custom).map((l) => l.key))
    const custom = customRows.map((r) => r.read() as { key: string; label: string })
    custom.forEach((c) => c.key && taken.add(c.key))
    custom.forEach((c) => { if (!c.key) c.key = licenseKey(c.label, taken) })
    return [...builtin.map((r) => r.read()), ...custom]
  }

  const status = el('p', { className: 'status', role: 'status' })
  const requireLicense = el('input', { type: 'checkbox', checked: licenses.require_license })
  const form = el('form', { className: 'profile-form' })
  form.addEventListener('submit', async (e) => {
    e.preventDefault()
    status.textContent = 'Enregistrement…'
    status.className = 'status'
    try {
      licenses = await api<LicensesAdmin>('PUT', '/licenses',
        { rules: readRules(), require_license: requireLicense.checked })
      renderList()
      renderEditor()
      flash('Enregistré ✓ — appliqué tout de suite, y compris aux liens déjà vérifiés.')
    } catch (err) {
      status.textContent = err instanceof Error ? err.message : String(err)
      status.className = 'status error'
    }
  })

  const seen = licenses.seen.length
    ? el('table', { className: 'licenses seen' },
      el('thead', {}, el('tr', {}, el('th', {}, 'Licence déclarée par la source'), el('th', {}, 'Reconnue comme'),
        el('th', {}, 'Liens'), el('th', {}, 'Téléchargement'))),
      el('tbody', {}, ...licenses.seen.map((s) => el('tr', {},
        el('td', {}, s.example
          ? el('a', { href: s.example, target: '_blank', rel: 'noopener noreferrer' }, s.license ?? '(non indiquée)')
          : s.license ?? '(non indiquée)'),
        el('td', {}, s.key ? licenses.licenses.find((l) => l.key === s.key)?.label ?? s.key : '—'),
        el('td', {}, String(s.count)),
        el('td', { className: s.allowed ? 'ok' : 'muted' }, s.allowed ? '✓ proposé' : s.reason ?? 'refusé')))))
    : el('p', { className: 'muted' }, 'Aucun lien vérifié pour le moment.')

  form.append(
    el('h2', {}, el('span', { className: 'editing' }, 'Réglages ', el('strong', {}, '⚖️ Licences'))),
    el('p', { className: 'hint' },
      'Le bouton ⬇ Télécharger est proposé sur tous les liens des sites pris en charge, sans condition ' +
      'de licence ; la licence déclarée par la source est affichée à côté. Les réglages ci-dessous ne ' +
      "servent qu'à restreindre ce bouton si nécessaire."),
    el('label', { className: 'field checkbox' }, requireLicense,
      el('span', {}, 'Ne proposer le téléchargement que pour les licences acceptées')),
    el('p', { className: 'hint' },
      "Décoché (par défaut), tous les liens sont téléchargeables. Coché, le bouton n'apparaît que si la " +
      'licence déclarée par la source fait partie des licences cochées ci-dessous.'),
    el('fieldset', {},
      el('legend', {}, 'Licences acceptées'),
      el('table', { className: 'licenses' }, el('tbody', {}, ...builtin.map((r) => r.row)))),
    el('fieldset', {},
      el('legend', {}, 'Licences ajoutées'),
      el('p', { className: 'hint' },
        "Une autre licence libre (GNU FDL, Licence Ouverte, WTFPL…) : elle est reconnue quand la licence " +
        "déclarée par la source contient l'un de ses textes. Les licences non libres sont refusées."),
      el('table', { className: 'licenses' }, customBody),
      customEmpty,
      addBtn),
    el('div', { className: 'actions' }, el('button', { type: 'submit' }, 'Enregistrer')),
    status,
    el('fieldset', {}, el('legend', {}, 'Licences rencontrées'), seen),
  )
  return form
}

// ---------- Test sur un livre ----------
let lastTestBook = ''

function testPanel(read: () => LinkProfile): HTMLElement {
  const bookId = el('input', { value: lastTestBook, placeholder: 'ISBN ou identifiant, ex. 9782221243626' })
  const lang = el('input', { value: 'fr', className: 'narrow', maxLength: 5 })
  const btn = el('button', { type: 'button', className: 'secondary' }, 'Tester')
  const out = el('div', { className: 'test-output' })

  btn.addEventListener('click', async () => {
    const id = bookId.value.replace(/[\s-]/g, '').trim() || bookId.value.trim()
    if (!id) return bookId.focus()
    lastTestBook = bookId.value
    out.replaceChildren(el('p', { className: 'status' }, 'Recherche en cours…'))
    try {
      const profile = read()
      profile.key = profile.key || 'essai'
      profile.label = profile.label || 'Essai'
      const r = await api<{ book: Book; links: WebLinks }>('POST', '/test', { book_id: id, lang: lang.value || 'fr', profile })
      out.replaceChildren(renderTest(r.book, r.links))
    } catch (err) {
      out.replaceChildren(el('p', { className: 'status error' }, err instanceof Error ? err.message : String(err)))
    }
  })
  return el('fieldset', { className: 'test' },
    el('legend', {}, 'Tester (sans enregistrer)'),
    el('div', { className: 'row' }, field('Livre', bookId), field('Langue', lang), el('div', { className: 'field end' }, btn)),
    out)
}

function renderTest(book: Book, links: WebLinks): HTMLElement {
  const queries = el('ol', { className: 'queries' }, ...links.queries.map((q) =>
    el('li', {}, el('code', {}, q.query), ' — ',
      q.error ? el('span', { className: 'error' }, `erreur (${q.error})`)
        : q.count === null ? el('span', { className: 'muted' }, 'non exécutée')
          : `${q.count} résultat(s) bruts`)))
  const results = el('ul', { className: 'results' }, ...links.results.map((r) =>
    el('li', {},
      el('a', { href: r.url, target: '_blank', rel: 'noopener noreferrer' }, r.title),
      el('small', {}, r.domain, r.duration ? ` · ⏱ ${formatDuration(r.duration)}` : '',
        r.preferred ? ' · ★ mis en avant' : '', ` · requête ${r.query + 1}`),
      r.content && el('p', {}, r.content))))
  return el('div', {},
    el('p', {}, 'Livre : ', el('strong', {}, book.title), book.authors.length ? ` — ${book.authors.join(', ')}` : ''),
    el('h3', {}, 'Requêtes envoyées'), queries,
    el('h3', {}, `${links.results.length} lien(s) retenu(s)`
      + (links.too_short ? ` — ${links.too_short} masqué(s) car trop court(s)` : '')), results)
}

// ---------- Démarrage ----------
// Compte administrateur connecté à l'app : accès direct ; sinon mot de passe ADMIN_PASSWORD
start().catch((err) => {
  if (sessionStorage.getItem(TOKEN_KEY) && err instanceof HttpError && err.status === 401) return
  showLogin(err instanceof HttpError && err.status === 403 ? err.message : '')
})
