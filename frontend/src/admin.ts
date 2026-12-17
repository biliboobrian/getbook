import './style.css'
import './admin.css'
import { formatAudio, formatDuration, formatSize, type Book, type DownloadJob, type WebLinks } from './api'
import { icon, type IconName } from './icons'
import { el, type Child } from './ui'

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
  item_kind?: 'audio' | 'text' | null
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
  user: { id: number; login: string; is_admin: boolean } | null
}

interface UserInfo {
  id: number
  login: string
  is_admin: boolean
  created_at: number
  last_seen: number | null
  invited_by: string | null
  sessions: number
}

interface StoredAudios {
  items: { job: DownloadJob; accessed_at: number; disk_bytes: number }[]
  total_bytes: number
  max_bytes: number
}

interface AdminInvite {
  id: string
  created_by: string | null
  admin: boolean
  created_at: number
  expires_at: number | null
  used_by: string | null
  used_at: number | null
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
const whoami = $<HTMLElement>('#whoami')
const list = $<HTMLUListElement>('#profile-list')
const editor = $<HTMLElement>('#editor')
const newBtn = $<HTMLButtonElement>('#new-profile')
const usersBtn = $<HTMLButtonElement>('#users-btn')
const usersSummary = $<HTMLElement>('#users-summary')
const audioBtn = $<HTMLButtonElement>('#audio-btn')
const audioSummary = $<HTMLElement>('#audio-summary')
const licensesBtn = $<HTMLButtonElement>('#licenses-btn')
const licensesSummary = $<HTMLElement>('#licenses-summary')

for (const span of document.querySelectorAll<HTMLElement>('[data-icon]')) {
  span.replaceWith(icon(span.dataset.icon as IconName))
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
    // sans mot de passe saisi : simple arrivée sans compte administrateur connecté
    showLogin(sessionStorage.getItem(TOKEN_KEY) ? 'Session expirée ou mot de passe incorrect.' : '')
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
  document.title = 'Administration — GetBook'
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
let info: AdminInfo = { fields: {}, searxng: false, user: null }
let profiles: LinkProfile[] = []
let licenses: LicensesAdmin = { licenses: [], seen: [], require_license: false }
let users: UserInfo[] = []
let invites: AdminInvite[] = []
let audios: StoredAudios = { items: [], total_bytes: 0, max_bytes: 0 }
// pseudo-sélections : pages hors types de recherche (impossibles comme clé de type)
const LICENSES_PAGE = '@licenses'
const USERS_PAGE = '@users'
const AUDIO_PAGE = '@audio'
// page affichée ('' = nouveau type), gardée au rechargement de la page
const SELECTED_KEY = 'getbook:admin-selected'
let selected: string | null = sessionStorage.getItem(SELECTED_KEY)

const EMPTY: LinkProfile = {
  key: '', label: '', icon: '🔎', enabled: true, order: 10, queries: ['"{title}" {author} '],
  mode: 'all', language: 'auto', categories: 'general', engines: '', max_results: 15,
  prefer_domains: [], exclude_domains: [], only_domains: [], min_duration: 0, require_duration: false, item_kind: 'text',
}

async function start() {
  ;[info, profiles, licenses, users, invites, audios] = await Promise.all([
    api<AdminInfo>('GET', '/info'), api<LinkProfile[]>('GET', '/profiles'), api<LicensesAdmin>('GET', '/licenses'),
    api<UserInfo[]>('GET', '/users'), api<AdminInvite[]>('GET', '/invites'), api<StoredAudios>('GET', '/downloads')])
  loginView.hidden = true
  adminView.hidden = false
  logoutBtn.hidden = !sessionStorage.getItem(TOKEN_KEY) // connexion par compte : déconnexion dans l'app
  whoami.replaceChildren(...(info.user ? ['Connecté : ', el('strong', {}, info.user.login)] : ['Mot de passe d\'administration']))
  passwordInput.value = ''
  loginError.textContent = ''
  if (selected === null || (selected && !selected.startsWith('@') && !profiles.some((p) => p.key === selected))) {
    selected = USERS_PAGE
  }
  sessionStorage.setItem(SELECTED_KEY, selected)
  renderList()
  renderEditor()
}

function select(page: string) {
  selected = page
  sessionStorage.setItem(SELECTED_KEY, page)
  renderList()
  renderEditor()
  window.scrollTo(0, 0)
}

newBtn.addEventListener('click', () => select(''))
usersBtn.addEventListener('click', () => select(USERS_PAGE))
audioBtn.addEventListener('click', async () => {
  audios = await api<StoredAudios>('GET', '/downloads').catch(() => audios)
  select(AUDIO_PAGE)
})
licensesBtn.addEventListener('click', () => select(LICENSES_PAGE))

function renderList() {
  usersBtn.className = selected === USERS_PAGE ? 'active' : ''
  usersSummary.textContent = `${users.length} compte(s)`
  audioBtn.className = selected === AUDIO_PAGE ? 'active' : ''
  audioSummary.textContent = `${audios.items.filter((i) => i.job.status === 'done').length} livre(s) · ${formatSize(audios.total_bytes)}`
  licensesBtn.className = selected === LICENSES_PAGE ? 'active' : ''
  const on = licenses.licenses.filter((l) => l.enabled).length
  licensesSummary.textContent = licenses.require_license
    ? `${on} / ${licenses.licenses.length} acceptée(s)`
    : 'sans restriction'
  newBtn.classList.toggle('active', selected === '')
  list.replaceChildren(...profiles.map((p) => {
    const btn = el('button', { type: 'button', className: (p.key === selected ? 'active' : '') + (p.enabled ? '' : ' off') },
      el('span', { className: 'side-emoji' }, p.icon || '🔎'),
      el('span', { className: 'side-label' }, p.label,
        el('small', {}, p.enabled ? `${p.queries.length} requête(s)` : 'désactivé')))
    btn.addEventListener('click', () => select(p.key))
    return el('li', {}, btn)
  }))
}

function pageHead(title: Child, text?: string): HTMLElement {
  return el('header', { className: 'page-head' }, el('h1', {}, title), text && el('p', {}, text))
}

// ---------- Utilisateurs ----------
const dateFmt = new Intl.DateTimeFormat('fr-FR', { day: 'numeric', month: 'short', year: 'numeric' })
const relFmt = new Intl.RelativeTimeFormat('fr-FR', { numeric: 'auto' })
const day = (t: number) => dateFmt.format(new Date(t * 1000))
function ago(t: number | null): string {
  if (!t) return 'jamais'
  const s = Math.round(Date.now() / 1000 - t)
  if (s < 600) return 'à l\'instant'
  if (s < 3600) return relFmt.format(-Math.round(s / 60), 'minute')
  if (s < 86400) return relFmt.format(-Math.round(s / 3600), 'hour')
  if (s < 30 * 86400) return relFmt.format(-Math.round(s / 86400), 'day')
  return `le ${day(t)}`
}

function avatar(name: string): HTMLElement {
  return el('span', { className: 'avatar' }, name.slice(0, 1).toUpperCase())
}

async function refreshUsers(status: HTMLElement, message = '') {
  ;[users, invites] = await Promise.all([api<UserInfo[]>('GET', '/users'), api<AdminInvite[]>('GET', '/invites')])
  renderList()
  if (selected === USERS_PAGE) {
    renderEditor()
    if (message) flash(message)
  } else if (message) {
    status.textContent = message
  }
}

function usersPanel(): HTMLElement {
  const status = el('p', { className: 'status', role: 'status' })
  const fail = (err: unknown) => {
    status.textContent = err instanceof Error ? err.message : String(err)
    status.className = 'status error'
  }
  const me = info.user?.id

  // --- nouveau lien d'invitation ---
  const asAdmin = el('input', { type: 'checkbox' })
  const created = el('div', { className: 'invite-result' })
  const createBtn = el('button', { type: 'button', className: 'primary' }, icon('share'), 'Créer un lien d\'invitation')
  createBtn.addEventListener('click', async () => {
    try {
      const inv = await api<{ path: string; expires_at: number }>('POST', '/invites', { admin: asAdmin.checked })
      const url = new URL(inv.path, location.origin).href
      const input = el('input', { className: 'invite-url', value: url, readOnly: true })
      input.addEventListener('focus', () => input.select())
      const copy = el('button', { type: 'button', className: 'ghost' }, icon('copy'), 'Copier')
      copy.addEventListener('click', () => navigator.clipboard.writeText(url).then(
        () => { copy.lastChild!.textContent = 'Copié ✓' }, () => input.focus()))
      ;[users, invites] = await Promise.all([api<UserInfo[]>('GET', '/users'), api<AdminInvite[]>('GET', '/invites')])
      inviteList.replaceChildren(...inviteRows())
      created.replaceChildren(el('div', { className: 'invite-link' }, input, copy),
        el('small', { className: 'dim' }, `${asAdmin.checked ? 'Compte administrateur — ' : ''}une seule inscription, valable jusqu'au ${day(inv.expires_at)}.`))
    } catch (err) {
      fail(err)
    }
  })

  // --- comptes ---
  const userRow = (u: UserInfo): HTMLElement => {
    const actions = el('div', { className: 'user-actions' })
    const row = el('li', { className: 'user-row' },
      avatar(u.login),
      el('div', {},
        el('span', { className: 'user-name' }, u.login,
          u.is_admin ? el('span', { className: 'badge' }, 'Admin') : null,
          u.id === me ? el('span', { className: 'badge soft' }, 'vous') : null),
        el('span', { className: 'user-meta' },
          [`Inscrit le ${day(u.created_at)}`, u.invited_by ? `invité par ${u.invited_by}` : null,
            `vu ${ago(u.last_seen)}`, `${u.sessions} appareil(s) connecté(s)`].filter(Boolean).join(' · '))),
      actions)

    const toggle = el('button', { type: 'button', className: 'ghost', disabled: u.id === me },
      u.is_admin ? 'Retirer admin' : 'Rendre admin')
    toggle.addEventListener('click', async () => {
      try {
        users = await api<UserInfo[]>('PATCH', `/users/${u.id}`, { is_admin: !u.is_admin })
        await refreshUsers(status, u.is_admin ? `${u.login} n'est plus administrateur.` : `${u.login} est maintenant administrateur.`)
      } catch (err) {
        fail(err)
      }
    })

    const passBtn = el('button', { type: 'button', className: 'ghost' }, 'Mot de passe')
    passBtn.addEventListener('click', () => {
      if (row.querySelector('.user-form')) return row.querySelector<HTMLInputElement>('.user-form input')?.focus()
      const pass = el('input', { type: 'password', placeholder: 'Nouveau mot de passe', minLength: 8, maxLength: 128, required: true, autocomplete: 'new-password' })
      const save = el('button', { type: 'submit', className: 'primary small' }, 'Enregistrer')
      const cancel = el('button', { type: 'button', className: 'ghost small' }, 'Annuler')
      const form = el('form', { className: 'user-form' }, pass, save, cancel,
        el('small', { className: 'dim' }, 'Au moins 8 caractères. Le compte sera déconnecté de tous ses appareils.'))
      cancel.addEventListener('click', () => form.remove())
      form.addEventListener('submit', async (e) => {
        e.preventDefault()
        try {
          await api('PATCH', `/users/${u.id}`, { password: pass.value })
          await refreshUsers(status, `Mot de passe de ${u.login} changé.`)
        } catch (err) {
          fail(err)
        }
      })
      row.append(form)
      pass.focus()
    })

    const del = el('button', { type: 'button', className: 'ghost danger', disabled: u.id === me }, icon('trash'), 'Supprimer')
    del.addEventListener('click', async () => {
      if (!confirm(`Supprimer le compte « ${u.login} » ? Il sera déconnecté et ne pourra plus se connecter.`)) return
      try {
        await api('DELETE', `/users/${u.id}`)
        await refreshUsers(status, `Compte ${u.login} supprimé.`)
      } catch (err) {
        fail(err)
      }
    })
    if (u.id === me) toggle.title = del.title = 'Impossible sur votre propre compte'
    actions.append(toggle, passBtn, del)
    return row
  }

  // --- invitations ---
  const inviteList = el('ul', { className: 'invite-list' })
  const inviteRows = (): HTMLElement[] => {
    if (!invites.length) return [el('li', { className: 'dim' }, 'Aucune invitation.')]
    return invites.map((i) => {
      const expired = !i.used_by && i.expires_at !== null && i.expires_at * 1000 < Date.now()
      const state = i.used_by ? `utilisée par ${i.used_by}${i.used_at ? ` le ${day(i.used_at)}` : ''}`
        : expired ? 'expirée' : `en attente, jusqu'au ${day(i.expires_at!)}`
      const revoke = !i.used_by && !expired ? el('button', { type: 'button', className: 'ghost danger small' }, 'Révoquer') : null
      revoke?.addEventListener('click', async () => {
        try {
          await api('DELETE', `/invites/${i.id}`)
          await refreshUsers(status, 'Invitation révoquée : le lien ne fonctionne plus.')
        } catch (err) {
          fail(err)
        }
      })
      return el('li', { className: `invite-row ${i.used_by ? 'used' : expired ? 'expired' : 'pending'}` },
        el('span', {}, `Lien du ${day(i.created_at)}`, i.admin ? ' ' : '', i.admin ? el('span', { className: 'badge' }, 'Admin') : null,
          el('br'), el('small', {}, `créé par ${i.created_by ?? 'l\'administration'} · ${state}`)),
        revoke)
    })
  }
  inviteList.replaceChildren(...inviteRows())

  document.title = 'Utilisateurs — Administration GetBook'
  return el('div', {},
    pageHead('Utilisateurs', 'Comptes qui ont accès à l\'application. On ne s\'inscrit que par un lien d\'invitation à usage unique.'),
    status,
    el('section', { className: 'panel' },
      el('h2', {}, 'Inviter quelqu\'un'),
      el('div', { className: 'invite-new' }, createBtn,
        el('label', { className: 'field checkbox' }, asAdmin, el('span', {}, 'Compte administrateur'))),
      created),
    el('section', { className: 'panel' },
      el('h2', {}, `Comptes (${users.length})`),
      el('ul', { className: 'user-list' }, ...users.map(userRow))),
    el('section', { className: 'panel' }, el('h2', {}, 'Invitations'), inviteList))
}

// ---------- Livres audio du serveur ----------
function audioPanel(): HTMLElement {
  const status = el('p', { className: 'status', role: 'status' })
  const used = audios.max_bytes ? Math.min(1, audios.total_bytes / audios.max_bytes) : 0
  const bar = el('span', { className: 'progress' }, el('span'))
  ;(bar.firstElementChild as HTMLElement).style.width = `${Math.round(used * 100)}%`

  const row = (i: StoredAudios['items'][number]): HTMLElement => {
    const j = i.job
    const title = j.book?.title ?? j.title ?? j.filename ?? j.url
    const state = j.status === 'done' ? null
      : j.status === 'error' ? `échec : ${j.error ?? 'inconnu'}`
        : `en préparation${j.progress != null ? ` (${Math.round(j.progress * 100)} %)` : ''}`
    const del = el('button', { type: 'button', className: 'ghost danger small', disabled: j.status === 'queued' || j.status === 'running' },
      icon('trash'), 'Supprimer')
    del.addEventListener('click', async () => {
      if (!confirm(`Supprimer « ${title} » du serveur ? Le fichier audio disparaîtra de la bibliothèque de tous les comptes.`)) return
      try {
        await api('DELETE', `/downloads/${j.id}`)
        audios = await api<StoredAudios>('GET', '/downloads')
        renderList()
        renderEditor()
        flash(`« ${title} » supprimé (${formatSize(i.disk_bytes)} libérés).`)
      } catch (err) {
        status.textContent = err instanceof Error ? err.message : String(err)
        status.className = 'status error'
      }
    })
    const link = el('a', { href: j.url, target: '_blank', rel: 'noopener noreferrer' }, new URL(j.url).hostname.replace(/^www\./, ''))
    return el('li', { className: 'audio-row' + (j.status === 'done' ? '' : ' partial') },
      el('div', {},
        el('strong', {}, title),
        el('span', { className: 'user-meta' }, ...[j.book && j.title ? `${j.title} · ` : '', link,
          ` · ${i.disk_bytes ? formatSize(i.disk_bytes) : 'aucun fichier'}`,
          j.status === 'done' && formatAudio(j.audio, j.filename) ? ` · ${formatAudio(j.audio, j.filename)}` : '',
          ` · écouté ou demandé ${ago(i.accessed_at)}`]),
        state ? el('span', { className: 'user-meta error' }, state) : null),
      del)
  }

  const done = audios.items.filter((i) => i.job.status === 'done')
  const others = audios.items.filter((i) => i.job.status !== 'done')
  document.title = 'Livres audio — Administration GetBook'
  return el('div', {},
    pageHead('Livres audio', 'Fichiers audio préparés sur le serveur, communs à tous les comptes. Une suppression retire le livre de la bibliothèque de tout le monde ; il peut être préparé à nouveau depuis la page du livre.'),
    el('section', { className: 'panel' },
      el('h2', {}, 'Place utilisée'),
      el('p', { className: 'space' }, el('strong', {}, formatSize(audios.total_bytes)),
        audios.max_bytes ? ` sur ${formatSize(audios.max_bytes)} — au-delà, les livres les moins récemment écoutés sont supprimés automatiquement.` : ''),
      bar),
    status,
    el('section', { className: 'panel' },
      el('h2', {}, `Dans la bibliothèque (${done.length})`),
      done.length ? el('ul', { className: 'user-list' }, ...done.map(row)) : el('p', { className: 'muted' }, 'Aucun livre audio.')),
    others.length ? el('section', { className: 'panel' },
      el('h2', {}, `Préparations en cours ou échouées (${others.length})`),
      el('p', { className: 'hint' }, 'Hors bibliothèque. Supprimer une entrée libère ses fichiers partiels et la retire de cette liste.'),
      el('ul', { className: 'user-list' }, ...others.map(row))) : null)
}

// ---------- Éditeur ----------
function field(label: string, input: HTMLElement, hint?: string): HTMLElement {
  return el('label', { className: 'field' }, el('span', {}, label), input, hint && el('small', {}, hint))
}

function renderEditor() {
  if (selected === USERS_PAGE) return editor.replaceChildren(usersPanel())
  if (selected === AUDIO_PAGE) return editor.replaceChildren(audioPanel())
  if (selected === LICENSES_PAGE) return editor.replaceChildren(licensesPanel())
  const isNew = selected === ''
  const p: LinkProfile = structuredClone(isNew ? EMPTY : profiles.find((x) => x.key === selected) ?? EMPTY)

  const key = el('input', { value: p.key, required: true, pattern: '[a-z0-9][a-z0-9\\-]{0,30}', placeholder: 'ex. bd' })
  if (!isNew) key.readOnly = true
  const label = el('input', { value: p.label, required: true, maxLength: 40, placeholder: 'ex. BD numérique' })
  const iconInput = el('input', { value: p.icon, maxLength: 8, className: 'narrow' })
  const order = el('input', { type: 'number', value: String(p.order), className: 'narrow' })
  const enabled = el('input', { type: 'checkbox', checked: p.enabled })
  const kindOf = p.item_kind ?? (p.key.includes('audio') ? 'audio' : 'text')
  const itemKind = el('select', {},
    el('option', { value: 'audio', selected: kindOf === 'audio' }, 'Livre audio (page audio)'),
    el('option', { value: 'text', selected: kindOf === 'text' }, 'Texte / ebook (page texte)'))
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
    key: key.value.trim(), label: label.value.trim(), icon: iconInput.value.trim(), enabled: enabled.checked,
    order: Number(order.value) || 0, queries: lines(queries), mode: mode.value as LinkProfile['mode'],
    language: language.value.trim() || 'auto', categories: categories.value.trim() || 'general',
    engines: engines.value.trim(), max_results: Number(maxResults.value) || 15,
    prefer_domains: lines(prefer), exclude_domains: lines(exclude), only_domains: lines(only),
    min_duration: Math.max(0, Math.round(Number(minDuration.value) || 0)),
    require_duration: requireDuration.checked,
    item_kind: itemKind.value as 'audio' | 'text',
  })

  const status = el('p', { className: 'status', role: 'status' })
  const form = el('form', { className: 'profile-form' })
  const saveBtn = el('button', { type: 'submit', className: 'primary' }, isNew ? 'Créer le type' : 'Enregistrer')
  const deleteBtn = !isNew && el('button', { type: 'button', className: 'ghost danger' }, icon('trash'), 'Supprimer')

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
    pageHead(isNew ? 'Nouveau type de recherche' : `${p.icon} ${p.label}`.trim(),
      'Chaque type actif est un bouton de la page livre : il cherche le livre sur le web (SearXNG) avec les requêtes ci-dessous.'),
    !info.searxng && el('p', { className: 'warning' }, "SearXNG n'est pas configuré (SEARXNG_URL) : les boutons ne s'affichent pas dans l'app."),
    el('fieldset', { className: 'panel' },
      el('legend', {}, 'Bouton'),
      el('div', { className: 'row' },
        field('Libellé du bouton', label),
        field('Icône', iconInput),
        field('Identifiant', key, isNew ? 'minuscules, chiffres, tirets' : 'non modifiable'),
        field('Ordre', order),
        field('Résultats', itemKind, 'type des items créés'),
        el('label', { className: 'field checkbox' }, enabled, el('span', {}, 'Actif')))),
    el('fieldset', { className: 'panel' },
      el('legend', {}, 'Requêtes'),
      field('Une requête par ligne (mots-clés libres + variables)', queries,
        'Guillemets = expression exacte. Une variable vide est ignorée.'),
      chips,
      field('Exécution', mode)),
    el('fieldset', { className: 'panel' },
      el('legend', {}, 'Options SearXNG'),
      el('div', { className: 'row' },
        field('Langue', language, 'auto = langue de l\'app, ou fr, en…'),
        field('Catégories', categories, 'ex. general, videos'),
        field('Moteurs', engines, 'ex. duckduckgo,bing,qwant'),
        field('Résultats max', maxResults))),
    el('fieldset', { className: 'panel' },
      el('legend', {}, 'Sites'),
      el('div', { className: 'row' },
        field('Sites autorisés uniquement', only, 'vide = tous les sites ; sinon seuls ceux-ci sont affichés'),
        field('Sites mis en avant (dans cet ordre)', prefer, 'un domaine par ligne, ex. audible.fr'),
        field('Sites exclus', exclude, 'un domaine par ligne ; les sites pirates sont toujours exclus')),
      siteHint),
    el('fieldset', { className: 'panel' },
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
  document.title = `${isNew ? 'Nouveau type' : p.label} — Administration GetBook`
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
    const remove = el('button', { type: 'button', className: 'ghost danger small', title: 'Supprimer' }, 'Supprimer')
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
  const addBtn = el('button', { type: 'button', className: 'ghost' }, '+ Ajouter une licence')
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
    pageHead('⚖️ Licences',
      'Le bouton ⬇ Télécharger est proposé sur tous les liens des sites pris en charge, sans condition ' +
      'de licence ; la licence déclarée par la source est affichée à côté. Les réglages ci-dessous ne ' +
      "servent qu'à restreindre ce bouton si nécessaire."),
    el('section', { className: 'panel' },
      el('label', { className: 'field checkbox flush' }, requireLicense,
        el('span', {}, 'Ne proposer le téléchargement que pour les licences acceptées')),
      el('p', { className: 'hint' },
        "Décoché (par défaut), tous les liens sont téléchargeables. Coché, le bouton n'apparaît que si la " +
        'licence déclarée par la source fait partie des licences cochées ci-dessous.')),
    el('fieldset', { className: 'panel' },
      el('legend', {}, 'Licences acceptées'),
      el('div', { className: 'table-wrap' }, el('table', { className: 'licenses' }, el('tbody', {}, ...builtin.map((r) => r.row))))),
    el('fieldset', { className: 'panel' },
      el('legend', {}, 'Licences ajoutées'),
      el('p', { className: 'hint' },
        "Une autre licence libre (GNU FDL, Licence Ouverte, WTFPL…) : elle est reconnue quand la licence " +
        "déclarée par la source contient l'un de ses textes. Les licences non libres sont refusées."),
      el('div', { className: 'table-wrap' }, el('table', { className: 'licenses' }, customBody)),
      customEmpty,
      addBtn),
    el('div', { className: 'actions' }, el('button', { type: 'submit', className: 'primary' }, 'Enregistrer')),
    status,
    el('fieldset', { className: 'panel' }, el('legend', {}, 'Licences rencontrées'), el('div', { className: 'table-wrap' }, seen)),
  )
  document.title = 'Licences — Administration GetBook'
  return form
}

// ---------- Test sur un livre ----------
let lastTestBook = ''

function testPanel(read: () => LinkProfile): HTMLElement {
  const bookId = el('input', { value: lastTestBook, placeholder: 'Titre, auteur ou ISBN, ex. Les Évadées Marc Levy' })
  const lang = el('input', { value: 'fr', className: 'narrow', maxLength: 5 })
  const btn = el('button', { type: 'button', className: 'ghost' }, 'Tester')
  const out = el('div', { className: 'test-output' })

  btn.addEventListener('click', async () => {
    // ISBN tapé avec espaces ou tirets : nettoyé ; un titre reste tel quel
    const raw = bookId.value.trim()
    const id = /^[\d\s-]{10,17}[\dXx]?$/.test(raw) ? raw.replace(/[\s-]/g, '') : raw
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
  return el('fieldset', { className: 'panel test' },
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
