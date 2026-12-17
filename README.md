# getbook

Application **PWA installable** de recherche de **métadonnées de livres** : titre, auteurs, jaquette, synopsis, éditeur, date, ISBN, pages, genres.

Sources, toutes via des API ouvertes, interrogées en parallèle :

| Source | Apport |
|---|---|
| **Google Books** | large couverture, synopsis, jaquettes (clé API recommandée) |
| **BnF** (catalogue général) | dépôt légal : tous les livres publiés en France, nouveautés comprises ; jaquettes |
| **Sudoc** (ABES) | catalogue des bibliothèques universitaires ; souvent un résumé |
| **swisscovery** (SLSP) | réseau des bibliothèques suisses, dont la Suisse romande |
| **Open Library** | couverture internationale, jaquettes |
| **Wikipédia** | synopsis complémentaire sur la page d'un livre (si `CONTACT` est défini) |

Les résultats sont fusionnés et dédoublonnés par ISBN et par titre + auteur, chaque fiche étant complétée par les autres sources, puis reclassés par ressemblance avec la recherche. Les serveurs sont ménagés (requêtes espacées, pause de 5 min après un refus) : la BnF bloque temporairement les clients trop insistants.

## Ebook et livre audio (SearXNG)

Sur la page d'un livre, les boutons **Ebook** et **Audiobook** lancent une recherche web via une instance **SearXNG** privée, intégrée à l'image Docker (lancée dans le conteneur sur `127.0.0.1:8888`, non exposée) : titre + auteur + « ebook epub » ou « livre audio ». Les liens trouvés (librairies, plateformes de livres audio, bibliothèques…) sont mis en cache 3 jours et s'affichent sous la fiche en **cartes**, comme les résultats de recherche.

Chaque résultat devient un **item** enregistré en base : *audio* (livre audio) ou *texte* (ebook) selon le type de recherche. Le serveur l'identifie : le titre web est nettoyé (« Livre audio », « YouTube », « Partie 1 »…), comparé au livre de la page, et sinon cherché dans les catalogues (titre + auteur). Les cartes sont rangées en trois sections : **ce livre**, **autres livres trouvés** (même auteur, même série… avec leur vraie jaquette) et **non identifiés**. L'identification se fait en tâche de fond : les cartes se complètent en quelques secondes.

La **bibliothèque** ne contient que des items : les livres audio préparés sur le serveur (d'office) et les items ajoutés avec « Ajouter à la bibliothèque » (ebooks, livres audio d'autres sites). Un livre disponible en audio et en ebook y figure donc deux fois. Elle se présente en cartes groupées par type (livres audio, ebooks) ; une carte ouvre la page de détail, son bouton lance l'écoute. Un second onglet, **File d'attente** (`/bibliotheque/file`), suit les livres audio en cours de préparation sur le serveur, groupés en téléchargement, conversion et en attente (dans l'ordre de passage). Chacun peut y interrompre ses propres demandes (en attente, en téléchargement ou en conversion) ; si d'autres comptes attendent le même livre, seule sa demande est retirée et la préparation continue pour eux. Les administrateurs voient qui a demandé chaque livre et peuvent tout interrompre. Sur l'accueil, « Reprendre l'écoute » fonctionne de même et « Consultés récemment » ne montre que les items audio et texte ouverts.

Une carte ouvre la page de l'item : `/audio/…` pour un livre audio (préparation et écoute du fichier, lien vers le site) ou `/ebook/…` pour un ebook (lien vers la librairie), avec le synopsis et les détails du livre identifié.

## Téléchargement des liens vidéo / audio (yt-dlp)

À côté de chaque lien YouTube, Dailymotion, Vimeo, SoundCloud ou archive.org (LibriVox), l'app propose un bouton **⬇ Télécharger** : le serveur récupère la meilleure piste audio disponible avec [yt-dlp](https://github.com/yt-dlp/yt-dlp), la convertit en **Opus 64 kbit/s** (`.opus`) avec ffmpeg, puis l'app propose le fichier. À débit égal, Opus est le meilleur codec avec perte (devant l'AAC, loin devant le MP3) ; il est lu par Chrome, Firefox et Edge (Android, ordinateurs) et par les Safari récents. Un livre en plusieurs chapitres (archive.org) est livré en `.zip` de `.opus`. Un fichier préparé dans un autre format avant cette conversion est refait à la demande suivante. Les liens des autres sites restent de simples liens.

La **licence déclarée par la source** (Creative Commons, domaine public, licence standard YouTube…) est affichée à côté du bouton ; elle ne conditionne pas le téléchargement. L'administration peut l'exiger (*Téléchargements → Licences*). Les fichiers sont gardés dans le volume `/data/downloads` : 30 jours après la dernière demande, et dans la limite de 10 Go (les plus anciens sont supprimés). YouTube change souvent : reconstruire l'image régulièrement met yt-dlp à jour.

## Chapitres

Un livre audio en un seul fichier est découpé en chapitres dans le lecteur (liste « Chapitres », boutons précédent / suivant, titre sur l'écran verrouillé) :

- **chapitres du fichier** : yt-dlp y copie ceux de la vidéo d'origine (horodatages de la description YouTube…), avec leurs titres ;
- sinon, pour un fichier de plus de 20 min, **repères sur les longs silences** (les pauses entre chapitres sont plus longues que celles entre phrases) : « Partie 1, 2… », au moins 5 min chacune, signalés comme approximatifs.

Analyse faite une fois par fichier (ffprobe / ffmpeg, ~45 s pour 9 h d'audio, un livre à la fois), après la préparation ; au démarrage, les livres déjà présents sont analysés. Un livre en plusieurs fichiers (archive zip) a déjà une piste par chapitre.

## Comptes et invitations

L'application demande une connexion (identifiant + mot de passe) ; toute l'API est réservée aux comptes connectés (session par cookie HttpOnly, 180 jours, prolongée à l'usage). On ne s'inscrit que sur **invitation** :

- **Premier compte (administrateur)** : tant qu'aucun compte n'existe, le serveur accepte un lien d'inscription `/inscription/<jeton>`. Le jeton est celui de `ADMIN_SETUP_TOKEN`, sinon un jeton aléatoire écrit dans les logs au démarrage (`docker compose logs getbook | grep inscription`). Le compte créé avec est administrateur.
- **Inviter quelqu'un** : chaque compte a un bouton **Partager l'app** (page *Compte*, et barre latérale). Chaque clic crée un lien unique, valable 30 jours, qui ne sert qu'à une seule inscription ; la page *Compte* liste ses invitations et qui les a utilisées.
- **Inscription** : le lien ouvre une page de création de compte (identifiant, mot de passe d'au moins 8 caractères et confirmation).

Mots de passe hachés en scrypt ; jetons de session et d'invitation gardés en base sous forme d'empreinte. Après 10 échecs de connexion en 10 minutes, une adresse IP doit patienter.

## Administration (`/admin/`)

L'administration (ouverte aux comptes administrateurs, ou avec `ADMIN_PASSWORD`) gère les **types de recherche web** : chaque type actif devient un bouton de la page livre. Pour chaque type :

- **plusieurs requêtes**, une par ligne : mots-clés libres + variables du livre (`{title}`, `{full_title}`, `{author}`, `{authors}`, `{isbn}`, `{publisher}`, `{year}`) ;
- **exécution** : toutes les requêtes en parallèle (résultats fusionnés, dédoublonnés) ou l'une après l'autre jusqu'à obtenir des résultats ;
- langue, catégories et moteurs SearXNG, nombre maximal de résultats ;
- **sites autorisés** (si la liste est remplie, seuls ces sites sont affichés), **sites mis en avant** (affichés en premier) et **sites exclus** ;
- **durée minimale** : un résultat plus court (extrait, bande-annonce) est masqué ; la durée vient des vidéos (catégorie `videos`) ou du texte de la page (« Durée : 11 h 02 min ») ;
- bouton **Tester** : exécute le type (même non enregistré) sur un livre et montre chaque requête envoyée et les liens retenus.

**Licences** (section *Téléchargements*) : la licence déclarée par la source est reconnue (domaine public, CC0, CC BY, CC BY-SA, CC BY-ND, CC BY-NC, CC BY-NC-SA, CC BY-NC-ND, Licence Art Libre ; toutes reconnues par défaut) et affichée à côté du bouton ⬇ Télécharger, sans condition. Une option **Ne proposer le téléchargement que pour les licences acceptées** (décochée par défaut) permet de restreindre le bouton aux licences cochées. Des **synonymes** servent à reconnaître une licence libre écrite autrement par une source, et d'autres licences libres (GNU FDL, Licence Ouverte…) peuvent être **ajoutées** : un nom et les textes qui les désignent dans la licence déclarée par la source. La page liste aussi les **licences rencontrées** dans les liens vérifiés et le verdict de chacune. Un changement s'applique aussitôt, y compris aux liens déjà vérifiés. Les licences non libres (tous droits réservés, licence standard YouTube) ne sont jamais reconnues comme licences libres.

Chaque type indique aussi le genre des items créés (livre audio ou texte). Les types Ebook et Audiobook sont créés par défaut. Modifier un type invalide son cache. Sans `ADMIN_PASSWORD`, seuls les comptes administrateurs y ont accès.

Les moteurs de bibliothèques pirates de SearXNG sont désactivés (`searxng/settings.yml`) et les sites de téléchargement illégal connus sont écartés des résultats.

## Cache serveur

Tout est mis en cache dans le volume `/data` :

- **Base SQLite** (`/data/getbook.db`, mode WAL, index sur les ISBN) :
  - toutes les fiches de livres vues, enrichies au fil des sources (aucun champ n'est perdu) ;
  - les recherches : 24 h si toutes les sources ont répondu, 10 min sinon ;
  - les pages livre complètes : 7 jours.
  Si toutes les sources sont en panne, la dernière version connue est servie.
- **Jaquettes** (`/data/covers/`) : plusieurs fournisseurs essayés dans l'ordre jusqu'à obtenir une vraie image — grande image de la source (BnF, Google Books…), **Google Books HD par ISBN** (sans clé), **Open Library par ISBN**, puis vignette de la source ; les images « pas de couverture » sont reconnues et écartées. Téléchargées une seule fois à la première demande, compressées en **WebP** (600 px et vignette 220 px), servies par `/api/covers/…` avec un cache navigateur d'un an. Une jaquette inexistante n'est pas redemandée avant 7 jours.

`GET /api/stats` donne le contenu du cache (livres, recherches, jaquettes, tailles).

Une **seule image Docker** : l'API FastAPI sert à la fois `/api/*` et le front compilé à la racine.

```
getbook/
├── frontend/   PWA (Vite + TypeScript + vite-plugin-pwa)
├── backend/    API (FastAPI + httpx)
└── Dockerfile  build du front puis image Python qui sert le tout
```

## Lancer avec Docker

```bash
cp .env.example .env      # renseigner GOOGLE_BOOKS_API_KEY (recommandé)
docker compose up -d --build
```

→ http://localhost:8080 (app) · http://localhost:8080/docs (doc de l'API)

### Sur le serveur (image Docker Hub)

```yaml
services:
  getbook:
    image: biliboobrian/getbook:latest
    restart: unless-stopped
    environment:
      GOOGLE_BOOKS_API_KEY: ${GOOGLE_BOOKS_API_KEY}
      CONTACT: ${CONTACT}
      ADMIN_PASSWORD: ${ADMIN_PASSWORD}
      ADMIN_SETUP_TOKEN: ${ADMIN_SETUP_TOKEN}
    volumes:
      - getbook-data:/data
    ports:
      - "8080:8000"

volumes:
  getbook-data:
```

SearXNG est inclus dans l'image : rien d'autre à installer pour les boutons Ebook / Audiobook.

La PWA n'est installable qu'en **HTTPS** (ou sur `localhost`) : à mettre derrière ton reverse proxy / domaine.

## API

| Méthode | Route | Paramètres |
|---|---|---|
| GET | `/api/books` | `q` (titre, auteur ou ISBN, requis), `lang` (`fr` par défaut, vide = toutes), `page`, `limit` (20) |
| GET | `/api/books/{id}` | fiche complète d'un livre (`id` = ISBN, `gb-…` ou `ol-OL…W`) : toutes les sources interrogées par ISBN et fusionnées |
| GET | `/api/openlibrary/works/{OLxxxW}/description` | synopsis Open Library d'une œuvre |
| GET | `/api/link-kinds` | types de recherche web actifs (boutons de la page livre) |
| GET | `/api/books/{id}/links/{type}` | liens web du type (`ebook`, `audiobook`…) via SearXNG |
| GET | `/api/books/{id}/items/{type}` | mêmes résultats en items identifiés (`match` : `same`, `other`, `unknown`) ; redemander tant que `pending` > 0 |
| GET | `/api/items/{id}` | un item (audio ou texte) et le livre qu'il contient |
| GET | `/api/library` | bibliothèque : items audio (fichiers préparés, liens ajoutés) et texte (ebooks ajoutés) |
| PUT / DELETE | `/api/items/{id}/library` | ajoute l'item à la bibliothèque / l'en retire |
| POST | `/api/auth/login` · `/api/auth/logout` | connexion `{login, password}` (cookie de session) · déconnexion |
| GET | `/api/auth/me` | compte connecté (401 sans session) |
| GET | `/api/auth/invites/{jeton}` | lien d'invitation encore valable ? `{valid, admin}` |
| POST | `/api/auth/register` | `{token, login, password, password_confirm}` : création du compte, puis connexion |
| POST · GET | `/api/invites` | nouveau lien d'invitation à usage unique · invitations du compte |
| GET/PUT/DELETE | `/api/admin/profiles[/{type}]` | gestion des types (compte administrateur, ou en-tête `Authorization: Bearer <ADMIN_PASSWORD>`) |
| POST | `/api/admin/test` | essai d'un type sur un livre : `{book_id, lang, profile}` |
| GET | `/api/media/check?url=…` | contrôle d'un lien : site pris en charge, licence déclarée (`license`, `license_key` pour l'affichage) |
| POST | `/api/downloads` | `{url}` : prépare le téléchargement (403 si le réglage des licences le refuse) |
| POST | `/api/downloads/{id}/cancel` | interrompt une préparation (la sienne ; toutes pour un administrateur) |
| GET | `/api/downloads/{id}` · `/api/downloads/{id}/file` | avancement · fichier |
| GET | `/api/downloads/{id}/chapters` | chapitres d'un fichier unique : `{status: ready\|pending\|none, source: file\|silence, chapters: [{title, start}]}` |
| GET | `/api/covers/{hash}-{l\|s}.webp` | jaquette compressée (l = 600 px, s = vignette 220 px) |
| GET | `/api/stats` | contenu du cache serveur |
| GET | `/api/health` | — |

Un ISBN-10 ou ISBN-13, avec ou sans tirets, déclenche une recherche exacte par ISBN.

Chaque livre a sa page dans l'app : `/livre/<ISBN>` (ou `/livre/<id source>` sans ISBN), partageable et rechargeable. Les livres consultés sont gardés sur l'appareil.
Si une source tombe, l'autre répond quand même (`errors` dans la réponse).

## Configuration

| Variable | Défaut | Rôle |
|---|---|---|
| `GOOGLE_BOOKS_API_KEY` | — | Clé Google Books. **Fortement recommandée** : sans clé, le quota anonyme est partagé et souvent épuisé (erreurs 429), seule Open Library répond alors |
| `SEARXNG_SECRET` | aléatoire | Clé secrète du SearXNG intégré ; sans valeur, une clé aléatoire est tirée à chaque démarrage |
| `SEARXNG_URL` | `http://127.0.0.1:8888` (image Docker) | URL de SearXNG : par défaut celui intégré à l'image ; une autre URL utilise une instance externe (le SearXNG intégré n'est alors pas lancé), vide désactive les boutons Ebook / Audiobook |
| `CONTACT` | — | E-mail ou URL de contact transmis aux sources (User-Agent). Obligatoire pour activer Wikipédia |
| `ADMIN_SETUP_TOKEN` | aléatoire | Jeton du lien d'inscription du premier compte (administrateur) : `/inscription/<jeton>`, valable tant qu'aucun compte n'existe. Sans valeur, un jeton aléatoire est écrit dans les logs au démarrage |
| `ADMIN_PASSWORD` | — | Mot de passe facultatif de l'administration `/admin/`, en plus des comptes administrateurs. Choisir un mot de passe long, et servir le site en HTTPS |
| `DOWNLOADS_ENABLED` | `true` | Téléchargement des liens vidéo / audio (yt-dlp) |
| `DOWNLOADS_MAX_GB` | `10` | Place disque maximale des fichiers téléchargés |
| `DOWNLOADS_KEEP_DAYS` | `30` | Durée de conservation après la dernière demande |
| `DOWNLOAD_MAX_FILE_MB` | `2048` | Taille maximale d'un fichier |
| `DOWNLOADS_CONCURRENT` | `3` | Nombre de livres audio préparés en même temps (1 à 10) ; les suivants attendent leur tour |
| `SEARCH_TTL` | `86400` | Validité d'une recherche en cache (s) |
| `PARTIAL_SEARCH_TTL` | `600` | Idem quand une source était en panne (s) |
| `BOOK_TTL` | `604800` | Validité d'une page livre complète (s) |
| `DATA_DIR` | `/data` | Dossier du cache (base + jaquettes) |
| `REQUEST_TIMEOUT` | `10` | Timeout des appels aux sources (s) |
| `PORT` | `8080` | Port exposé (docker-compose) |

Obtenir une clé Google Books (gratuit) : [Google Cloud Console](https://console.cloud.google.com/) → activer **Books API** → *Identifiants* → *Créer une clé API*.

## Développement

```bash
# API (terminal 1)
cd backend
python -m venv .venv && . .venv/bin/activate     # Windows : .venv\Scripts\activate
pip install -r requirements-dev.txt
pytest
uvicorn app.main:app --reload                    # http://localhost:8000

# Front (terminal 2)
cd frontend
npm install
npm run dev                                      # http://localhost:5173, /api proxifié vers :8000
```

## CI : image Docker Hub

Le workflow [.github/workflows/docker.yml](.github/workflows/docker.yml) lance les tests à chaque push et pull request. L'image (amd64 + arm64) n'est construite et poussée sous `<DOCKERHUB_USERNAME>/getbook` que sur un tag :

- push sur `main`, pull request → tests seulement
- tag `v1.2.3` → `1.2.3`, `1.2`, `1`, `v1.2.3`, `latest` et `sha-xxxxxxx`
- autre tag (ex. `beta`) → `beta`, `latest` et `sha-xxxxxxx`
- lancement manuel (*Actions → CI → Run workflow*) → tests + image

Pour publier une version : `git tag v1.0.0 && git push origin v1.0.0`.

À configurer dans *Settings → Secrets and variables → Actions → Secrets* (sans eux, l'image est construite mais pas publiée) :

| Type | Nom | Valeur |
|---|---|---|
| Secret | `DOCKERHUB_USERNAME` | nom d'utilisateur Docker Hub |
| Secret | `DOCKERHUB_TOKEN` | access token Docker Hub (Read & Write) |
