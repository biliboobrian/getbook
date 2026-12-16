// Petites aides d'affichage partagées par l'app et le lecteur
export type Child = Node | string | null | undefined | false

export function el<K extends keyof HTMLElementTagNameMap>(
  tag: K, props: Partial<HTMLElementTagNameMap[K]> = {}, ...children: Child[]
): HTMLElementTagNameMap[K] {
  const node = Object.assign(document.createElement(tag), props)
  node.append(...children.filter((c): c is Node | string => !!c))
  return node
}

/** Bouton icône accessible (libellé lu par les lecteurs d'écran et en info-bulle). */
export function iconButton(icon: SVGElement, label: string, className = 'icon-btn'): HTMLButtonElement {
  const b = el('button', { type: 'button', className, title: label }, icon)
  b.setAttribute('aria-label', label)
  return b
}

let toastTimer = 0
export function toast(message: string, ms = 4000): void {
  let box = document.querySelector<HTMLElement>('.toast')
  if (!box) {
    box = el('div', { className: 'toast', role: 'status' })
    document.body.append(box)
  }
  box.textContent = message
  box.classList.add('show')
  clearTimeout(toastTimer)
  toastTimer = window.setTimeout(() => box!.classList.remove('show'), ms)
}

/** 3725 → « 1:02:05 », 65 → « 1:05 » */
export function clock(seconds: number): string {
  if (!Number.isFinite(seconds) || seconds < 0) return '--:--'
  const s = Math.floor(seconds)
  const h = Math.floor(s / 3600)
  const m = Math.floor((s % 3600) / 60)
  const ss = String(s % 60).padStart(2, '0')
  return h ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`
}

/** « 003 - 02 - The Raven.mp3 » → « 02 - The Raven » */
export function trackTitle(name: string): string {
  return name.replace(/\.[a-z0-9]{2,4}$/i, '').replace(/^\d{3} - /, '')
}

/** Couleur stable dérivée d'un texte (visuel par défaut sans jaquette). */
export function hue(text: string): number {
  let h = 0
  for (const c of text) h = (h * 31 + c.charCodeAt(0)) % 360
  return h
}

export function artwork(src: string | null, title: string, className: string, eager = false): HTMLElement {
  const placeholder = () => {
    const d = el('div', { className: `${className} art-placeholder` }, title.trim().slice(0, 1).toUpperCase() || '♪')
    d.style.setProperty('--h', String(hue(title)))
    return d
  }
  if (!src) return placeholder()
  const img = el('img', { className, src, alt: '', loading: eager ? 'eager' : 'lazy', decoding: 'async' })
  img.referrerPolicy = 'no-referrer'
  img.onerror = () => {
    // jaquette pas (encore) disponible : visuel par défaut, puis nouveaux essais discrets ;
    // le serveur peut la trouver un peu plus tard (source momentanément indisponible)
    const shown = placeholder()
    img.replaceWith(shown)
    retryArtwork(img, shown, 0)
  }
  return img
}

const ARTWORK_RETRIES = [15_000, 60_000, 240_000]

function retryArtwork(img: HTMLImageElement, shown: HTMLElement, attempt: number): void {
  if (attempt >= ARTWORK_RETRIES.length) return
  window.setTimeout(() => {
    if (!shown.isConnected) return // la page a changé
    const probe = new Image()
    probe.referrerPolicy = 'no-referrer'
    probe.onload = () => {
      if (!shown.isConnected) return
      img.onerror = null
      img.src = probe.src
      img.loading = 'eager'
      shown.replaceWith(img)
    }
    probe.onerror = () => retryArtwork(img, shown, attempt + 1)
    probe.src = img.src
  }, ARTWORK_RETRIES[attempt])
}
