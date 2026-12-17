// Comptes : page de connexion, création de compte par lien d'invitation, page « Compte »
// (partage de l'application par un lien d'invitation unique, déconnexion).
import {
  ApiError, checkInvite, createInvite, listInvites, login, logout, register, type InviteInfo, type NewInvite, type User,
} from './api'
import { icon } from './icons'
import { el, toast } from './ui'

const authRoot = document.querySelector<HTMLElement>('#auth')!

function showAuth(...content: HTMLElement[]) {
  document.body.classList.add('signed-out')
  authRoot.hidden = false
  authRoot.replaceChildren(el('div', { className: 'auth-card' },
    el('div', { className: 'auth-brand' }, el('img', { src: '/logo.svg', alt: '', width: 40, height: 40 }), el('span', {}, 'GetBook')),
    ...content))
}

function field(label: string, props: Partial<HTMLInputElement>): { box: HTMLLabelElement; input: HTMLInputElement } {
  const input = el('input', { required: true, ...props })
  return { box: el('label', { className: 'field' }, el('span', {}, label), input), input }
}

function errorText(err: unknown): string {
  if (err instanceof ApiError) return err.message
  return 'Serveur injoignable, vérifiez la connexion.'
}

// --- Connexion ---
export function showLogin(message = ''): void {
  document.title = 'Connexion — GetBook'
  const user = field('Identifiant', { name: 'username', autocomplete: 'username', autocapitalize: 'none', spellcheck: false, maxLength: 32 })
  const pass = field('Mot de passe', { type: 'password', name: 'password', autocomplete: 'current-password', maxLength: 128 })
  const error = el('p', { className: 'auth-error', role: 'alert' }, message)
  const submit = el('button', { type: 'submit', className: 'primary' }, 'Se connecter')
  const form = el('form', { className: 'auth-form' },
    el('h1', {}, 'Connexion'), user.box, pass.box, error, submit,
    el('p', { className: 'auth-note' }, 'Pas encore de compte ? Demandez un lien d\'invitation à un utilisateur de GetBook.'))
  form.addEventListener('submit', async (e) => {
    e.preventDefault()
    submit.disabled = true
    error.textContent = ''
    try {
      await login(user.input.value.trim(), pass.input.value)
      location.reload() // l'app redémarre connectée, sur la même page
    } catch (err) {
      error.textContent = errorText(err)
      pass.input.select()
      submit.disabled = false
    }
  })
  showAuth(form)
  user.input.focus()
}

// --- Création de compte (lien d'invitation) ---
export async function showRegister(token: string): Promise<void> {
  document.title = 'Créer un compte — GetBook'
  showAuth(el('p', { className: 'auth-note' }, 'Vérification de l\'invitation…'))
  let invite: { valid: boolean; admin: boolean }
  try {
    invite = await checkInvite(token)
  } catch (err) {
    return showAuth(el('h1', {}, 'Invitation'), el('p', { className: 'auth-error' }, errorText(err)))
  }
  if (!invite.valid) {
    const toLogin = el('button', { type: 'button', className: 'primary' }, 'Aller à la connexion')
    toLogin.addEventListener('click', () => {
      history.replaceState(null, '', '/')
      showLogin()
    })
    return showAuth(el('h1', {}, 'Lien expiré'),
      el('p', { className: 'auth-note' }, 'Ce lien d\'invitation n\'est plus valable : il a déjà servi ou il a expiré. Demandez-en un nouveau.'),
      toLogin)
  }

  const user = field('Identifiant', {
    name: 'username', autocomplete: 'username', autocapitalize: 'none', spellcheck: false,
    minLength: 3, maxLength: 32, pattern: '[A-Za-z0-9][A-Za-z0-9._\\-]{2,31}',
    title: '3 à 32 caractères : lettres, chiffres, point, tiret ou souligné',
  })
  const pass = field('Mot de passe', { type: 'password', name: 'new-password', autocomplete: 'new-password', minLength: 8, maxLength: 128 })
  const confirm = field('Confirmer le mot de passe', { type: 'password', name: 'confirm-password', autocomplete: 'new-password', maxLength: 128 })
  const hint = el('small', { className: 'field-hint' }, 'Au moins 8 caractères.')
  pass.box.append(hint)
  const mismatch = el('small', { className: 'field-hint' })
  confirm.box.append(mismatch)
  const checkMatch = () => {
    const bad = confirm.input.value !== '' && confirm.input.value !== pass.input.value
    confirm.input.setCustomValidity(bad ? 'Les mots de passe ne correspondent pas' : '')
    mismatch.textContent = bad ? 'Les mots de passe ne correspondent pas.' : confirm.input.value ? 'Les mots de passe correspondent.' : ''
    mismatch.classList.toggle('bad', bad)
  }
  pass.input.addEventListener('input', checkMatch)
  confirm.input.addEventListener('input', checkMatch)

  const error = el('p', { className: 'auth-error', role: 'alert' })
  const submit = el('button', { type: 'submit', className: 'primary' }, 'Créer mon compte')
  const form = el('form', { className: 'auth-form' },
    el('h1', {}, invite.admin ? 'Compte administrateur' : 'Créer votre compte'),
    el('p', { className: 'auth-note' }, invite.admin
      ? 'Premier compte de ce serveur : il pourra accéder à l\'administration et inviter d\'autres personnes.'
      : 'Vous avez été invité sur GetBook. Choisissez votre identifiant et votre mot de passe.'),
    user.box, pass.box, confirm.box, error, submit)
  form.addEventListener('submit', async (e) => {
    e.preventDefault()
    checkMatch()
    if (!form.reportValidity()) return
    submit.disabled = true
    error.textContent = ''
    try {
      await register(token, user.input.value.trim(), pass.input.value, confirm.input.value)
      location.replace('/')
    } catch (err) {
      error.textContent = errorText(err)
      submit.disabled = false
    }
  })
  showAuth(form)
  user.input.focus()
}

// --- Page « Compte » ---
const dateFmt = new Intl.DateTimeFormat('fr-FR', { day: 'numeric', month: 'long', year: 'numeric' })
const day = (t: number) => dateFmt.format(new Date(t * 1000))

function inviteRow(i: InviteInfo): HTMLElement {
  const expired = !i.used_by && i.expires_at !== null && i.expires_at * 1000 < Date.now()
  const [label, cls] = i.used_by
    ? [`Utilisée par ${i.used_by}${i.used_at ? ` le ${day(i.used_at)}` : ''}`, 'used']
    : expired ? ['Expirée', 'expired'] : [`En attente — valable jusqu'au ${day(i.expires_at!)}`, 'pending']
  return el('li', { className: `invite ${cls}` }, el('span', {}, `Lien du ${day(i.created_at)}`), el('small', {}, label))
}

/** Affiche le lien créé (copie, partage) ; ouvre le partage du système quand il existe. */
async function shareInvite(inv: NewInvite, box: HTMLElement, auto: boolean) {
  const url = new URL(inv.path, location.origin).href
  const data = { title: 'GetBook', text: 'Je t\'invite sur GetBook pour chercher et écouter des livres audio :', url }
  const link = el('input', { className: 'invite-url', value: url, readOnly: true })
  link.setAttribute('aria-label', 'Lien d\'invitation')
  link.addEventListener('focus', () => link.select())
  const copy = el('button', { type: 'button', className: 'ghost' }, icon('copy'), 'Copier')
  copy.addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(url)
      toast('Lien d\'invitation copié')
    } catch {
      link.focus()
      toast('Sélectionnez le lien pour le copier')
    }
  })
  const canShare = 'share' in navigator
  const share = canShare ? el('button', { type: 'button', className: 'ghost' }, icon('share'), 'Partager…') : null
  share?.addEventListener('click', () => navigator.share(data).catch(() => {}))
  box.replaceChildren(
    el('div', { className: 'invite-link' }, link, copy, share),
    el('small', { className: 'dim' }, `Pour une seule inscription, valable jusqu'au ${day(inv.expires_at)}.`))
  if (!auto) return
  if (canShare) {
    // sans attendre la fermeture de la feuille de partage ; refusé si le navigateur estime
    // le clic trop ancien : le bouton « Partager… » reste là
    navigator.share(data).catch(() => {})
  } else {
    await navigator.clipboard?.writeText(url).then(() => toast('Lien d\'invitation copié'), () => {})
  }
}

/** Page « Compte » ; renvoie la fonction qui crée et partage un nouveau lien d'invitation. */
export function renderAccount(view: HTMLElement, user: User | null): () => Promise<void> {
  document.title = 'Compte — GetBook'
  const result = el('div', { className: 'invite-result' })
  const invites = el('ul', { className: 'invites' })
  const shareBtn = el('button', { type: 'button', className: 'primary' }, icon('share'), 'Partager l\'application')

  const refreshInvites = () => listInvites()
    .then((list) => invites.replaceChildren(...(list.length ? list.map(inviteRow)
      : [el('li', { className: 'dim' }, 'Aucune invitation pour l\'instant.')])))
    .catch(() => {})

  const share = async () => {
    shareBtn.disabled = true
    try {
      const inv = await createInvite()
      await shareInvite(inv, result, true)
      refreshInvites()
    } catch (err) {
      toast(err instanceof ApiError ? err.message : 'Serveur injoignable')
    } finally {
      shareBtn.disabled = false
    }
  }
  shareBtn.addEventListener('click', share)

  const signOut = el('button', { type: 'button', className: 'ghost' }, icon('logout'), 'Se déconnecter')
  signOut.addEventListener('click', async () => {
    await logout().catch(() => {})
    location.replace('/')
  })

  const name = user?.login ?? '—'
  view.replaceChildren(
    el('header', { className: 'account-head' },
      el('span', { className: 'avatar' }, name.slice(0, 1).toUpperCase()),
      el('div', {}, el('h1', {}, name), el('span', { className: 'dim' }, user?.is_admin ? 'Administrateur' : 'Membre'))),
    el('section', { className: 'account-card' },
      el('h2', {}, 'Inviter quelqu\'un'),
      el('p', { className: 'muted' }, 'Chaque lien est unique et ne sert qu\'à une seule inscription. Il ouvre une page où la personne choisit son identifiant et son mot de passe.'),
      shareBtn, result),
    el('section', { className: 'account-card' }, el('h2', {}, 'Mes invitations'), invites),
    el('section', { className: 'account-actions' },
      user?.is_admin ? el('a', { className: 'ghost button', href: '/admin/' }, icon('external'), 'Administration') : null,
      signOut))
  if (user) refreshInvites()
  else invites.replaceChildren(el('li', { className: 'dim' }, 'Hors ligne.'))
  return share
}
