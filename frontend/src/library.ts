// Bibliothèque d'écoute : les livres audio du serveur (communs à tous les appareils),
// avec, gardées sur cet appareil, la position d'écoute et la liste des pistes.
import { sourceThumbnail, type AudioInfo, type BookRef, type Chapters, type DownloadJob, type Track } from './api'

export type LibraryBook = BookRef

export interface LibraryItem {
  id: string // identifiant du téléchargement sur le serveur
  itemId?: string // item audio (page /audio/…)
  url?: string // lien d'origine (vignette de la source à défaut de jaquette)
  title: string
  uploader: string | null
  filename: string
  size: number | null
  audio?: AudioInfo | null // format de compression
  book: LibraryBook | null
  addedAt: number
  tracks?: Track[]
  chapters?: Chapters // repères dans un fichier unique (une fois trouvés)
  position?: { track: number; time: number; duration?: number; at: number }
  finished?: boolean
}

const STORE = 'getbook:library'
type Listener = () => void
const listeners = new Set<Listener>()

function read(): LibraryItem[] {
  try {
    const items = JSON.parse(localStorage.getItem(STORE) ?? '[]')
    return Array.isArray(items) ? items : []
  } catch {
    return []
  }
}

function write(items: LibraryItem[]): void {
  try {
    localStorage.setItem(STORE, JSON.stringify(items))
  } catch {
    /* stockage plein ou indisponible */
  }
  for (const l of listeners) l()
}

export function onLibraryChange(l: Listener): void {
  listeners.add(l)
}

/** Du plus récemment écouté (ou ajouté) au plus ancien. */
export function libraryItems(): LibraryItem[] {
  return read().sort((a, b) => (b.position?.at ?? b.addedAt) - (a.position?.at ?? a.addedAt))
}

export function libraryItem(id: string): LibraryItem | undefined {
  return read().find((i) => i.id === id)
}

export function addToLibrary(job: DownloadJob, book: LibraryBook | null): LibraryItem {
  const items = read()
  const known = items.find((i) => i.id === job.id)
  if (known) {
    // fichier refait sur le serveur : mêmes pistes ? on ne peut pas le savoir, on les relira
    if (known.filename !== job.filename) {
      known.filename = job.filename ?? known.filename
      known.size = job.size
      delete known.tracks
    }
    if (book && !known.book) known.book = book
    write(items)
    return known
  }
  const item: LibraryItem = {
    id: job.id, url: job.url, title: job.title ?? job.filename ?? 'Sans titre', uploader: job.uploader,
    filename: job.filename ?? '', size: job.size, book, addedAt: Date.now(),
  }
  write([item, ...items])
  return item
}

export function updateItem(id: string, change: Partial<LibraryItem>, notify = true): void {
  const items = read()
  const item = items.find((i) => i.id === id)
  if (!item) return
  Object.assign(item, change)
  if (notify) write(items)
  else {
    try {
      localStorage.setItem(STORE, JSON.stringify(items))
    } catch {
      /* sans conséquence */
    }
  }
}

/** Aligne la bibliothèque sur le serveur : ajoute ses fichiers prêts, met à jour titre,
 * livre et taille, retire ce qui n'y est plus ; garde positions et pistes connues. */
export function syncLibrary(jobs: DownloadJob[], itemIds?: Map<string, string>): void {
  const local = new Map(read().map((i) => [i.id, i]))
  const now = Date.now()
  const items = jobs.filter((j) => j.status === 'done').map((job, n): LibraryItem => {
    const known = local.get(job.id)
    const sameFile = known?.filename === job.filename
    return {
      ...known,
      id: job.id,
      itemId: itemIds?.get(job.id) ?? known?.itemId,
      url: job.url,
      title: job.title ?? job.filename ?? 'Sans titre',
      uploader: job.uploader,
      filename: job.filename ?? '',
      size: job.size,
      audio: job.audio ?? known?.audio ?? null,
      book: job.book ?? known?.book ?? null,
      addedAt: known?.addedAt ?? now - n, // ordre du serveur pour les nouveaux
      tracks: sameFile ? known?.tracks : undefined,
      chapters: sameFile ? known?.chapters : undefined,
    }
  })
  write(items)
}

export function removeFromLibrary(id: string): void {
  write(read().filter((i) => i.id !== id))
}

/** Image d'un livre de la bibliothèque : jaquette du livre, sinon vignette de la source. */
export function itemArt(item: LibraryItem): string | null {
  return item.book?.cover ?? sourceThumbnail(item.url)
}

/** Part écoutée (0..1), d'après la piste en cours et le nombre de pistes. */
export function listened(item: LibraryItem): number {
  if (item.finished) return 1
  const p = item.position
  if (!p) return 0
  const count = item.tracks?.length ?? 1
  const inTrack = p.duration ? p.time / p.duration : 0
  return Math.min(1, (p.track + inTrack) / count)
}
