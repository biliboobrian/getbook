// Lecteur audio persistant : barre en bas (ordinateur, tablette), mini-lecteur extensible
// en plein écran (mobile). Reprise à la dernière position, chapitres, vitesse, écran verrouillé.
import { ApiError, downloadChapters, downloadTracks, trackUrl, type Chapter, type Track } from './api'
import { icon } from './icons'
import { itemArt, libraryItem, updateItem, type LibraryItem } from './library'
import { artwork, clock, el, iconButton, toast, trackTitle } from './ui'

const SPEEDS = [0.75, 1, 1.25, 1.5, 1.75, 2]
const SPEED_KEY = 'getbook:speed'
const VOLUME_KEY = 'getbook:volume'
const BACK = 15
const FORWARD = 30

const audio = new Audio()
audio.preload = 'metadata'

let item: LibraryItem | null = null
let tracks: Track[] = []
let index = 0
// Livre en un seul fichier : chapitres repérés dans ce fichier (navigation par position)
let marks: Chapter[] = []
let markSource: 'file' | 'silence' | null = null
let markIndex = 0
let seeking = false
let lastSave = 0
const listeners = new Set<() => void>()

// ---------- DOM ----------
const root = el('section', { className: 'player', hidden: true })
root.setAttribute('aria-label', 'Lecteur audio')

const artBox = el('div', { className: 'pl-art' })
const titleEl = el('strong', { className: 'pl-title' })
const subEl = el('span', { className: 'pl-sub' })
const now = el('button', { type: 'button', className: 'pl-now', title: 'Ouvrir le lecteur' },
  artBox, el('span', { className: 'pl-text' }, titleEl, subEl))

const playBtn = iconButton(icon('play'), 'Lecture', 'icon-btn pl-play')
const miniPlay = iconButton(icon('play'), 'Lecture', 'icon-btn pl-mini-play')
const prevBtn = iconButton(icon('prev'), 'Chapitre précédent', 'icon-btn pl-prev')
const nextBtn = iconButton(icon('next'), 'Chapitre suivant', 'icon-btn pl-next')
const backBtn = iconButton(icon('back'), `Reculer de ${BACK} s`)
const fwdBtn = iconButton(icon('forward'), `Avancer de ${FORWARD} s`)
const seek = el('input', { type: 'range', className: 'pl-seek', min: '0', max: '0', step: '1', value: '0' })
seek.setAttribute('aria-label', 'Position')
const cur = el('span', { className: 'pl-time' }, '0:00')
const total = el('span', { className: 'pl-time' }, '--:--')
const speedBtn = el('button', { type: 'button', className: 'pl-speed', title: 'Vitesse de lecture' }, '1×')
const queueBtn = iconButton(icon('queue'), 'Chapitres', 'icon-btn pl-queue-btn')
const muteBtn = iconButton(icon('volume'), 'Couper le son', 'icon-btn pl-mute')
const volume = el('input', { type: 'range', className: 'pl-volume', min: '0', max: '1', step: '0.05', value: '1' })
volume.setAttribute('aria-label', 'Volume')
const collapseBtn = iconButton(icon('down'), 'Réduire le lecteur', 'icon-btn pl-collapse')
const miniBar = el('div', { className: 'pl-mini-progress' }, el('span'))

root.append(
  collapseBtn,
  now,
  el('div', { className: 'pl-center' },
    el('div', { className: 'pl-controls' }, prevBtn, backBtn, playBtn, fwdBtn, nextBtn),
    el('div', { className: 'pl-timeline' }, cur, seek, total)),
  el('div', { className: 'pl-side' }, speedBtn, queueBtn, el('div', { className: 'pl-vol' }, muteBtn, volume)),
  miniPlay,
  miniBar,
)

// File des chapitres (panneau latéral sur grand écran, plein écran sur mobile)
const queueList = el('ol', { className: 'queue-list' })
const queueClose = iconButton(icon('close'), 'Fermer')
const queueNote = el('p', { className: 'queue-note', hidden: true },
  'Repères placés automatiquement sur les longs silences : ils peuvent tomber à côté d\'un vrai changement de chapitre.')
const queue = el('aside', { className: 'queue', hidden: true },
  el('header', {}, el('h2', {}, 'Chapitres'), queueClose), queueNote, queueList)
queue.setAttribute('aria-label', 'Chapitres')

export function mountPlayer(parent: HTMLElement): void {
  parent.append(queue, root)
}

export function onPlayerChange(l: () => void): void {
  listeners.add(l)
}

function changed(): void {
  document.body.classList.toggle('has-player', !!item)
  for (const l of listeners) l()
}

export function currentId(): string | null {
  return item?.id ?? null
}

export function isPlaying(): boolean {
  return !!item && !audio.paused
}

/** Ferme le lecteur s'il joue ce livre (livre supprimé du serveur). */
export function stopItem(id: string): void {
  if (item?.id !== id) return
  item = null
  tracks = []
  setMarks([], null)
  loads++ // ignore le chargement en cours
  audio.pause()
  audio.removeAttribute('src')
  audio.load()
  root.hidden = true
  document.body.classList.remove('player-open')
  queue.hidden = true
  if ('mediaSession' in navigator) navigator.mediaSession.metadata = null
  changed()
}

// ---------- lecture ----------
/** Écoute un élément de la bibliothèque : à la position donnée, sinon là où on s'était arrêté. */
export async function playItem(target: LibraryItem, track?: number, time?: number): Promise<void> {
  if (item?.id === target.id && track === undefined) {
    return toggle()
  }
  saveNow()
  item = libraryItem(target.id) ?? target
  try {
    tracks = item.tracks ?? await downloadTracks(item.id)
    if (!item.tracks) updateItem(item.id, { tracks }, false)
  } catch (err) {
    const gone = err instanceof ApiError && err.status === 404
    toast(gone
      ? 'Ce fichier n\'est plus sur le serveur : relancez le téléchargement depuis la page du livre.'
      : 'Lecture impossible pour le moment.')
    item = null
    changed()
    return
  }
  setMarks(tracks.length === 1 && item.chapters?.status === 'ready' ? item.chapters.chapters : [], item.chapters?.source ?? null)
  if (tracks.length === 1 && item.chapters?.status !== 'ready' && item.chapters?.status !== 'none') findMarks(item.id)
  const pos = item.finished ? undefined : item.position
  const startTrack = track ?? pos?.track ?? 0
  let startTime = time ?? (track === undefined ? pos?.time ?? 0 : 0)
  if (pos?.duration && startTime > pos.duration - 3) startTime = 0
  if (item.finished) updateItem(item.id, { finished: false }, false)
  if (chaptered()) markIndex = markAt(startTime)
  root.hidden = false
  drawNow()
  load(Math.min(startTrack, tracks.length - 1), startTime, true)
  changed()
}

/** Lance la lecture ; un refus du navigateur est signalé au lieu d'être ignoré. */
function tryPlay(): void {
  audio.play().catch((err: unknown) => {
    const name = err instanceof DOMException ? err.name : ''
    if (name === 'AbortError') return // autre piste choisie entre-temps
    drawPlay()
    if (name === 'NotAllowedError') toast('Le navigateur a bloqué la lecture : touchez ▶ pour l\'écouter.')
    else if (name === 'NotSupportedError') toast('Ce fichier audio n\'est pas lisible sur cet appareil.')
    else toast('Lecture impossible pour le moment.')
  })
}

let loads = 0
function load(n: number, time: number, autoplay: boolean): void {
  if (!item) return
  index = n
  const token = ++loads
  // position de reprise dans l'adresse (#t=) : la lecture peut démarrer tout de suite,
  // pendant le geste de l'utilisateur (exigé par les navigateurs mobiles, Android compris)
  audio.src = trackUrl(item.id, n) + (time > 0 ? `#t=${time.toFixed(1)}` : '')
  audio.defaultPlaybackRate = audio.playbackRate = speed()
  if (autoplay) tryPlay()
  audio.addEventListener('loadedmetadata', () => {
    if (token !== loads) return // une autre piste a été choisie entre-temps
    audio.playbackRate = speed()
    if (time > 0 && Math.abs(audio.currentTime - time) > 2) audio.currentTime = time
  }, { once: true })
  drawNow()
  drawQueue()
  mediaSession()
}

export function toggle(): void {
  if (!item) return
  if (audio.paused) tryPlay()
  else audio.pause()
}

function skip(seconds: number): void {
  if (!item) return
  const d = Number.isFinite(audio.duration) ? audio.duration : Infinity
  audio.currentTime = Math.min(Math.max(audio.currentTime + seconds, 0), d)
}

// ---------- chapitres ----------
const chaptered = () => marks.length > 1
/** Chapitre en cours : piste de l'archive, ou repère du fichier unique. */
const current = () => (chaptered() ? markIndex : index)
const count = () => (chaptered() ? marks.length : tracks.length)

function setMarks(list: Chapter[], source: 'file' | 'silence' | null): void {
  marks = list
  markSource = list.length > 1 ? source : null
  markIndex = markAt(audio.currentTime)
}

function markAt(t: number): number {
  let i = 0
  for (let k = 0; k < marks.length; k++) if (marks[k].start <= t + 0.5) i = k
  return i
}

/** Chapitres du fichier, cherchés par le serveur à la première écoute (quelques minutes au plus). */
async function findMarks(id: string, attempt = 0): Promise<void> {
  try {
    const found = await downloadChapters(id)
    if (found.status === 'pending') {
      if (attempt < 40) setTimeout(() => { if (item?.id === id) findMarks(id, attempt + 1) }, 15000)
      return
    }
    updateItem(id, { chapters: found }, false)
    if (item?.id !== id || tracks.length !== 1) return
    item.chapters = found
    setMarks(found.status === 'ready' ? found.chapters : [], found.source)
    drawNow()
    drawQueue()
    mediaSession()
    changed()
  } catch {
    /* sans chapitres : lecture du fichier d'un seul tenant */
  }
}

function syncMark(): void {
  if (!chaptered()) return
  const i = markAt(audio.currentTime)
  if (i === markIndex) return
  markIndex = i
  drawNow()
  drawQueue()
  mediaSession()
}

function go(n: number): void {
  if (!item || n < 0 || n >= count()) return
  if (chaptered()) {
    audio.currentTime = marks[n].start
    if (audio.paused) tryPlay()
    syncMark()
    return
  }
  load(n, 0, true)
}

function prev(): void {
  // comme partout : revient au début du chapitre, ou au précédent si on vient de commencer
  if (chaptered()) {
    const i = markAt(audio.currentTime)
    if (audio.currentTime - marks[i].start > 5 || i === 0) audio.currentTime = marks[i].start
    else go(i - 1)
    return
  }
  if (audio.currentTime > 5 || index === 0) audio.currentTime = 0
  else go(index - 1)
}

const next = () => go(current() + 1)

function speed(): number {
  const s = Number(localStorage.getItem(SPEED_KEY))
  return SPEEDS.includes(s) ? s : 1
}

function saveNow(notify = true): void {
  if (!item) return
  const duration = Number.isFinite(audio.duration) ? audio.duration : undefined
  updateItem(item.id, { position: { track: index, time: audio.currentTime, duration, at: Date.now() } }, notify)
  lastSave = Date.now()
}

// ---------- affichage ----------
function trackName(n: number): string {
  if (!item) return ''
  if (chaptered()) return marks[markIndex]?.title ?? item.title
  return tracks.length > 1 ? trackTitle(tracks[n]?.name ?? '') : item.title
}

function drawNow(): void {
  if (!item) return
  const book = item.book
  artBox.replaceChildren(artwork(itemArt(item), book?.title ?? item.title, 'pl-cover', true))
  const many = count() > 1
  titleEl.textContent = many ? trackName(index) : (book?.title ?? item.title)
  subEl.textContent = many
    ? `${book?.title ?? item.title} · ${markSource === 'silence' ? 'partie' : 'chapitre'} ${current() + 1}/${count()}`
    : (book ? book.authors.join(', ') || item.title : item.uploader ?? '')
  prevBtn.disabled = false
  nextBtn.disabled = current() >= count() - 1
  queueBtn.hidden = !many
  speedBtn.textContent = `${String(speed()).replace('.', ',')}×`
}

function drawPlay(): void {
  const playing = !audio.paused
  for (const b of [playBtn, miniPlay]) {
    b.replaceChildren(icon(playing ? 'pause' : 'play'))
    b.title = playing ? 'Pause' : 'Lecture'
    b.setAttribute('aria-label', b.title)
  }
  root.classList.toggle('playing', playing)
  if ('mediaSession' in navigator) navigator.mediaSession.playbackState = playing ? 'playing' : 'paused'
}

function drawTime(): void {
  const d = Number.isFinite(audio.duration) ? audio.duration : 0
  if (!seeking) {
    seek.max = String(Math.floor(d))
    seek.value = String(Math.floor(audio.currentTime))
    cur.textContent = clock(audio.currentTime)
  }
  total.textContent = d ? clock(d) : '--:--'
  const pct = d ? (audio.currentTime / d) * 100 : 0
  seek.style.setProperty('--pct', `${pct}%`)
  ;(miniBar.firstElementChild as HTMLElement).style.width = `${pct}%`
}

function drawQueue(): void {
  queueNote.hidden = markSource !== 'silence'
  if (chaptered()) {
    queueList.replaceChildren(...marks.map((m, n) => {
      const b = el('button', { type: 'button', className: 'queue-item' + (n === markIndex ? ' current' : '') },
        el('span', { className: 'queue-n' }, String(n + 1)),
        el('span', { className: 'queue-name' }, m.title),
        el('span', { className: 'queue-time' }, clock(m.start)))
      if (n === markIndex) b.setAttribute('aria-current', 'true')
      b.addEventListener('click', () => go(n))
      return el('li', {}, b)
    }))
    return
  }
  queueList.replaceChildren(...tracks.map((t, n) => {
    const b = el('button', { type: 'button', className: 'queue-item' + (n === index ? ' current' : '') },
      el('span', { className: 'queue-n' }, String(n + 1)),
      el('span', { className: 'queue-name' }, trackTitle(t.name)))
    if (n === index) b.setAttribute('aria-current', 'true')
    b.addEventListener('click', () => go(n))
    return el('li', {}, b)
  }))
}

function openQueue(open: boolean): void {
  queue.hidden = !open
  queueBtn.classList.toggle('active', open)
  if (open) queueList.querySelector('.current')?.scrollIntoView({ block: 'center' })
}

function expand(open: boolean): void {
  root.classList.toggle('expanded', open)
  document.body.classList.toggle('player-open', open)
}

// ---------- écran verrouillé, casque, touches multimédia ----------
function mediaSession(): void {
  if (!('mediaSession' in navigator) || !item) return
  const cover = itemArt(item)
  navigator.mediaSession.metadata = new MediaMetadata({
    title: trackName(index),
    artist: item.book?.authors.join(', ') || item.uploader || '',
    album: item.book?.title ?? item.title,
    artwork: cover ? [{ src: new URL(cover, location.href).href }] : [],
  })
}

if ('mediaSession' in navigator) {
  const ms = navigator.mediaSession
  const actions: [MediaSessionAction, MediaSessionActionHandler][] = [
    ['play', () => tryPlay()],
    ['pause', () => audio.pause()],
    ['seekbackward', (d) => skip(-(d.seekOffset ?? BACK))],
    ['seekforward', (d) => skip(d.seekOffset ?? FORWARD)],
    ['previoustrack', () => prev()],
    ['nexttrack', () => next()],
    ['seekto', (d) => { if (d.seekTime != null) audio.currentTime = d.seekTime }],
  ]
  for (const [action, handler] of actions) {
    try {
      ms.setActionHandler(action, handler)
    } catch {
      /* action non prise en charge par ce navigateur */
    }
  }
}

function positionState(): void {
  if (!('mediaSession' in navigator) || !Number.isFinite(audio.duration)) return
  try {
    navigator.mediaSession.setPositionState({
      duration: audio.duration, position: Math.min(audio.currentTime, audio.duration), playbackRate: audio.playbackRate,
    })
  } catch {
    /* valeurs transitoires */
  }
}

// ---------- événements ----------
audio.addEventListener('play', () => { drawPlay(); changed() })
audio.addEventListener('pause', () => { drawPlay(); saveNow(); changed() })
audio.addEventListener('timeupdate', () => {
  drawTime()
  syncMark()
  if (Date.now() - lastSave > 5000) saveNow(false)
})
audio.addEventListener('loadedmetadata', () => { drawTime(); positionState() })
audio.addEventListener('ratechange', positionState)
audio.addEventListener('seeked', () => { positionState(); syncMark() })
audio.addEventListener('ended', () => {
  if (!item) return
  if (index < tracks.length - 1) return go(index + 1)
  updateItem(item.id, { finished: true, position: { track: 0, time: 0, at: Date.now() } })
  drawPlay()
  changed()
})
audio.addEventListener('error', () => {
  if (!item || !audio.src) return
  toast('Lecture interrompue : fichier introuvable ou illisible.')
})

playBtn.addEventListener('click', toggle)
miniPlay.addEventListener('click', (e) => { e.stopPropagation(); toggle() })
prevBtn.addEventListener('click', prev)
nextBtn.addEventListener('click', next)
backBtn.addEventListener('click', () => skip(-BACK))
fwdBtn.addEventListener('click', () => skip(FORWARD))
seek.addEventListener('input', () => {
  seeking = true
  cur.textContent = clock(Number(seek.value))
  const d = Number(seek.max) || 1
  seek.style.setProperty('--pct', `${(Number(seek.value) / d) * 100}%`)
})
seek.addEventListener('change', () => {
  audio.currentTime = Number(seek.value)
  seeking = false
})
speedBtn.addEventListener('click', () => {
  const next = SPEEDS[(SPEEDS.indexOf(speed()) + 1) % SPEEDS.length]
  localStorage.setItem(SPEED_KEY, String(next))
  audio.playbackRate = next
  drawNow()
})
queueBtn.addEventListener('click', () => openQueue(queue.hasAttribute('hidden')))
queueClose.addEventListener('click', () => openQueue(false))
now.addEventListener('click', () => {
  if (matchMedia('(max-width: 639px)').matches) expand(!root.classList.contains('expanded'))
})
collapseBtn.addEventListener('click', () => expand(false))

function setVolume(v: number): void {
  audio.volume = v
  audio.muted = v === 0
  volume.value = String(v)
  volume.style.setProperty('--pct', `${v * 100}%`)
  muteBtn.replaceChildren(icon(v === 0 ? 'mute' : 'volume'))
  localStorage.setItem(VOLUME_KEY, String(v))
}
let beforeMute = 1
volume.addEventListener('input', () => setVolume(Number(volume.value)))
muteBtn.addEventListener('click', () => {
  if (audio.volume > 0) { beforeMute = audio.volume; setVolume(0) } else setVolume(beforeMute || 1)
})
setVolume(Number(localStorage.getItem(VOLUME_KEY) ?? 1))

// Raccourcis clavier (hors champs de saisie) : espace, flèches gauche / droite
document.addEventListener('keydown', (e) => {
  if (!item || e.ctrlKey || e.metaKey || e.altKey) return
  const t = e.target as HTMLElement
  if (t.closest('input, select, textarea, button, a, [contenteditable]')) return
  if (e.key === ' ') { e.preventDefault(); toggle() }
  else if (e.key === 'ArrowLeft') skip(-BACK)
  else if (e.key === 'ArrowRight') skip(FORWARD)
  else if (e.key === 'Escape') { openQueue(false); expand(false) }
})
window.addEventListener('pagehide', () => saveNow(false))
window.addEventListener('resize', () => {
  if (!matchMedia('(max-width: 639px)').matches) expand(false)
})
