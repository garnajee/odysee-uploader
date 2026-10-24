# odysee-uploader

Préparation et publication de vidéos sur Odysee, en deux programmes séparés.

| Programme | Responsabilité |
|---|---|
| `odysee_prepare_upload.py` | Lit `config.toml`, identifie le profil, construit les métadonnées, convertit la vidéo en MP4 lisible par les navigateurs et écrit `*.upload.json`. **Ne se connecte pas à Odysee.** |
| `odysee_tus_upload.py` | Se connecte au compte, sélectionne la chaîne, envoie le MP4 par TUS, publie le claim via `stream_create` et retourne son `claim_id`. **Ne traite aucun média.** |

Le mode historique OdyseeSync (paquet ZIP + Receptacle) reste disponible avec
`--odysync`.

Dépôt : <https://github.com/garnajee/odysee-uploader>

---

## Sommaire

1. [Architecture](#1-architecture)
2. [Prérequis et installation](#2-prérequis-et-installation)
3. [Configuration](#3-configuration)
4. [Étape 1 — préparer la vidéo](#4-étape-1--préparer-la-vidéo)
5. [Étape 2 — uploader et publier](#5-étape-2--uploader-et-publier)
6. [Exemple complet](#6-exemple-complet)
7. [Mode OdyseeSync](#7-mode-odysseesync)
8. [Tests](#8-tests)
9. [Sécurité](#9-sécurité)
10. [Dépannage](#10-dépannage)
11. [Limites connues](#11-limites-connues)
12. [Licence](#12-licence)

---

## 1. Architecture

Le code est découpé en modules à responsabilité unique :

```text
odysee-uploader/
├── odysee_prepare_upload.py      # point d'entrée mince
├── odysee_tus_upload.py          # point d'entrée mince
├── odysee_uploader/
│   ├── cli_prepare.py            # arguments + présentation de la préparation
│   ├── cli_upload.py             # arguments + présentation de l'upload
│   ├── config.py                 # découverte/fusion TOML, .env, profils
│   ├── credentials.py            # priorité des identifiants
│   ├── metadata.py               # titres, descriptions, licences, claim
│   ├── media.py                  # ffprobe, remux/transcodage ffmpeg
│   ├── preparation.py            # orchestration préparation + JSON
│   ├── http.py                   # client HTTP standard library
│   ├── tus.py                    # TUS (create/head/patch) + reprise
│   ├── auth.py                   # /user/new, /user/signin, /user/me
│   ├── channels.py               # channel_list et sélection de chaîne
│   ├── thumbnail_upload.py       # envoi vers thumbs.odycdn.com
│   ├── publishing.py             # asynqueries + stream_create + polling
│   ├── odysync.py                # transport historique OdyseeSync
│   ├── progress.py               # affichage de progression
│   ├── errors.py                 # hiérarchie d'erreurs
│   ├── constants.py              # endpoints et constantes
│   └── util.py                   # SHA-256, formats, écritures atomiques
├── tests/                        # tests hors ligne (unittest)
├── config.example.toml
├── .env.example
├── pyproject.toml
├── LICENSE
└── README.md
```

Chaque service reçoit ses dépendances (client HTTP, API, cache) par
constructeur. Les points d'entrée ne contiennent que l'analyse des arguments et
l'affichage ; ils délèguent immédiatement au paquet.

---

## 2. Prérequis et installation

- Python **3.11+** (pour `tomllib`) ;
- `ffmpeg` et `ffprobe` dans le `PATH` pour la préparation ;
- aucune dépendance Python externe.

macOS :

```bash
brew install ffmpeg
```

Vérification :

```bash
python3 --version
ffmpeg -version | head -1
ffprobe -version | head -1
```

Cloner le dépôt :

```bash
git clone https://github.com/garnajee/odysee-uploader.git
cd odysee-uploader
```

Les scripts fonctionnent directement depuis le dépôt :

```bash
python3 odysee_prepare_upload.py --help
python3 odysee_tus_upload.py --help
```

Installation optionnelle en tant que paquet (ajoute les commandes
`odysee-prepare` et `odysee-upload`) :

```bash
python3 -m pip install -e .
odysee-prepare --help
odysee-upload --help
```

---

## 3. Configuration

### 3.1 Identifiants

Trois sources sont acceptées, par ordre de priorité :

1. variables d'environnement :

   ```bash
   export ODYSEE_EMAIL='mon-compte@example.com'
   export ODYSEE_PASSWORD='mon-mot-de-passe'
   ```

2. fichier `.env` :

   ```dotenv
   ODYSEE_EMAIL=mon-compte@example.com
   ODYSEE_PASSWORD=mon-mot-de-passe
   ```

3. section `[user]` de `config.toml` :

   ```toml
   [user]
   email = "mon-compte@example.com"
   password = "mon-mot-de-passe"
   ```

Une variable déjà présente dans l'environnement n'est jamais écrasée par
`.env`. Les alias `LBRY_EMAIL`, `LBRY_PASSWORD` et `LBRY_AUTH_TOKEN` sont aussi
acceptés. `ODYSEE_AUTH_TOKEN` / `--auth-token` permettent de réutiliser une
session sans mot de passe.

### 3.2 Découverte de `config.toml`

Sans option `--config`, les fichiers sont cherchés dans cet ordre :

1. `config.toml` puis `config.toml.local` du dossier courant ;
2. sinon, les mêmes fichiers à la racine du dépôt.

`config.toml.local` est fusionné par-dessus `config.toml` : il peut contenir les
identifiants réels et les surcharges locales, tandis que `config.toml` reste
versionnable. `ODYSEE_CONFIG` ou `--config CHEMIN` forcent un fichier unique.

Le fichier `.env` est cherché dans le dossier courant, la racine du dépôt et le
dossier du `config.toml` ; `--env-file CHEMIN` force un fichier précis.

**Ne commitez jamais `.env` ni `config.toml.local` s'ils contiennent des
identifiants.** Ils sont déjà présents dans `.gitignore`.

### 3.3 Structure du `config.toml`

```toml
[user]
email = "mon-compte@example.com"
password = "mon-mot-de-passe"

[files]
video_format = ".mp4"
excluded = []
thumbnail_path = "./data/"

[upload]
channel = "Ma chaîne principale"
channel_url = "@ma-chaine-principale"
channel_url2 = "@ma-chaine-secondaire"
deposit = 0.01
price = false
language = "fr"
license_type = "creativeCommons"
license_notice = "Attribution 4.0 International"

[common]
telegram_url = "https://t.me/exemple"
download_url = "https://example.com/telechargements"
odysee_url = "https://odysee.com/@ma-chaine-principale:5"
odysee_url2 = "https://odysee.com/@ma-chaine-secondaire:6"

# {content} est remplacé par la description du profil.
description_template = """
{content}

Liens utiles :

- groupe communautaire (telegram) : {telegram_url}
- chaîne principale : {odysee_url}
- chaîne secondaire : {odysee_url2}
- téléchargements : {download_url}
"""

[profiles.cpva]
identifier = "cpva-"
pretty_name = "Ça peut vous arriver"
thumbnail_path = "cpva.jpg"
tags = ["ca peut vous arriver", "julien courbet", "m6"]
description = """
Émission « Ça Peut Vous Arriver » présentée par Julien Courbet sur RTL/M6.
"""

[profiles.lemaillonfaible]
identifier = "le.maillon.faible."
pretty_name = "Le maillon faible |"
thumbnail_path = "le.maillon.faible.jpg"
tags = ["le maillon faible", "m6", "documentaire"]
channel = "Ma chaîne secondaire"
description = """
Émission « Le maillon faible ».
"""
```

Clés utiles d'un profil :

| Clé | Rôle |
|---|---|
| `identifier` | préfixe du nom de fichier qui déclenche le profil |
| `pretty_name` | base du titre Odysee |
| `description` | contenu inséré dans `{content}` |
| `tags` | liste de tags |
| `channel` | chaîne cible ; sinon `[upload].channel` |
| `title_channel` | suffixe de titre distinct de la chaîne cible (facultatif) |
| `thumbnail_path` | vignette, résolue via `[files].thumbnail_path` |

Un exemple complet est fourni dans `config.example.toml`.

---

## 4. Étape 1 — préparer la vidéo

```bash
python3 odysee_prepare_upload.py "/chemin/vers/cpva-12-03-2026.mkv"
```

Le programme :

1. découvre `config.toml` / `config.toml.local` ;
2. sélectionne le profil dont l'`identifier` préfixe le nom du fichier ;
3. calcule le titre, le nom de claim, la description, les tags, la chaîne, la
   langue, la licence et le dépôt ;
4. résout la vignette locale ;
5. convertit la vidéo en **MP4 H.264 + AAC, `yuv420p`, `+faststart`** ;
6. écrit `cpva-12-03-2026.upload.json` à côté du MP4.

### 4.1 Sélection du profil

Le profil dont l'`identifier` est un préfixe du nom de fichier est retenu ; en
cas de plusieurs correspondances, le préfixe le plus long gagne. `--profile NOM`
force un profil, `--require-profile` refuse une vidéo sans profil correspondant,
et sans correspondance le programme fait une préparation générique avec un
avertissement.

### 4.2 Titre

La logique de l'ancien `odysee-uploader` est reprise :

| Nom de fichier | Titre produit |
|---|---|
| `cpva-12-03-2026.mkv` | `Ça peut vous arriver \| 12/03/2026 \| Ma chaîne principale` |
| `le.maillon.faible.Un.titre.S02E03.06.05.2026.mkv` | `Le maillon faible \| Un Titre S02E03 \| 06/05/2026 \| Ma chaîne secondaire` |
| `le.maillon.faible.S02E03.06.05.2026.mkv` | `Le maillon faible \| S02E03 \| 06/05/2026 \| Ma chaîne secondaire` |
| autre nom | nom nettoyé + suffixe de chaîne |

Le suffixe est `title_channel`, sinon `channel` du profil, sinon
`[upload].channel`. `--title` force le titre complet.

### 4.3 Description

La description du profil remplace `{content}` dans
`[common].description_template`. Les autres variables `{nom}` sont remplacées
par les clés de `[common]`. Une variable absente est signalée et laissée telle
quelle. `--description` force la description finale.

### 4.4 Conversion MP4

Le programme interroge les flux avec `ffprobe` :

- **déjà compatible** (MP4 + H.264 + AAC + `yuv420p`) et sortie identique à la
  source : aucun traitement ; avec `--output`, simple remux vers le fichier
  demandé ;
- **flux compatibles dans un autre conteneur** (par exemple MKV H.264/AAC) :
  **remux** sans réencodage, avec `-c copy` :

  ```text
  ffmpeg -y -hide_banner -loglevel warning -nostdin \
      -i source.mkv -map 0:0 -map 0:1 -c copy \
      -sn -dn -movflags +faststart sortie.mp4
  ```

- **codecs ou pix_fmt incompatibles** (MPEG-4, HEVC, MP3, 10 bits…) :
  **transcodage** `libx264` (`crf 20`, `preset medium`, `yuv420p`) + AAC 160 kb/s
  stéréo, dimensions rendues paires.

Un MP4 existant déjà compatible est réutilisé, sauf `--force`. Le fichier est
écrit via un `.part.mp4` puis renommé, pour ne jamais laisser un MP4 tronqué.
`--no-transcode` autorise uniquement le remux et échoue si un réencodage serait
nécessaire.

> La préparation peut être longue sur une grosse vidéo : le transcodage est
> effectué une seule fois, avant l'upload.

### 4.5 Options principales

| Option | Rôle |
|---|---|
| `--config TOML` | fichier de configuration explicite |
| `--profile NOM` | force un profil |
| `--require-profile` | échoue si aucun profil ne correspond |
| `--title`, `--name`, `--description` | forcent les métadonnées |
| `--tag TAG` | tag supplémentaire, répétable ou avec virgules |
| `--channel`, `--thumbnail`, `--language`, `--license`, `--bid` | forcent les valeurs |
| `--output MP4` | chemin du MP4 préparé |
| `--metadata-out JSON` | chemin du JSON |
| `--no-write` | ne pas écrire le JSON |
| `--dry-run` | calcule tout sans convertir ni écrire |
| `--no-transcode` | refuse le réencodage |
| `--force` | refait la conversion |
| `--json` | sortie JSON sur stdout |
| `--ffmpeg`, `--ffprobe` | chemins explicites des outils |

Exemples :

```bash
# Simulation, aucun fichier écrit
python3 odysee_prepare_upload.py video.mkv --dry-run

# Forcer le profil et refaire la conversion
python3 odysee_prepare_upload.py video.mkv --profile cpva --force

# Sortie JSON pour un autre outil
python3 odysee_prepare_upload.py video.mkv --json > metadata.json
```

### 4.6 Métadonnées JSON

Le fichier `*.upload.json` contient notamment :

```json
{
  "schema": 1,
  "source": "/chemin/video.mkv",
  "video": "/chemin/video.mp4",
  "profile": "cpva",
  "title": "Ça peut vous arriver | 12/03/2026 | Ma chaîne principale",
  "name": "cpva-12-03-2026",
  "description": "…",
  "tags": ["cpva", "julien courbet", "m6"],
  "channel": "Ma chaîne principale",
  "language": "fr",
  "languages": ["fr"],
  "license": "Creative Commons Attribution 4.0 International",
  "bid": "0.01000000",
  "thumbnail_path": "/chemin/data/cpva.jpg",
  "thumbnail_url": "",
  "video_action": "remux",
  "video_codec": "h264",
  "audio_codec": "aac",
  "pix_fmt": "yuv420p"
}
```

Les chemins relatifs du JSON sont résolus par rapport au fichier JSON lors de
l'upload.

---

## 5. Étape 2 — uploader et publier

Avec le JSON produit :

```bash
python3 odysee_tus_upload.py "/chemin/video.mp4" \
    --metadata "/chemin/video.upload.json"
```

Ou sans JSON, en passant les métadonnées à la main :

```bash
python3 odysee_tus_upload.py video.mp4 \
    --title "Ma vidéo" \
    --description "Description…" \
    --tag demo,demo2 \
    --channel "@ma-chaine"
```

Le programme refuse tout fichier qui n'est pas `.mp4` et renvoie vers
`odysee_prepare_upload.py`.

### 5.1 Déroulement

1. chargement de `.env` et `config.toml` ;
2. connexion : `/user/new`, `/user/signin`, `/user/me`, vérification de
   l'email ;
3. listing des chaînes via `channel_list` ;
4. sélection de la chaîne (principale par défaut, ou `--channel`,
   `--channel-index`, `--channel-id`) ;
5. envoi de la vignette locale sur `https://thumbs.odycdn.com/upload` si
   nécessaire ;
6. token d'upload, création TUS, envoi par blocs de 50 Mio ;
7. `stream_create` via l'API asynqueries ;
8. attente du résultat et affichage du `claim_id`, de l'URL LBRY et de l'URL
   web.

La publication est réelle : le claim est créé sur la chaîne choisie.

### 5.2 Priorité des métadonnées

Pour chaque champ, l'ordre est :

1. option de ligne de commande ;
2. JSON `--metadata` ;
3. `config.toml` (`[upload]`) ;
4. valeur par défaut.

Les identifiants suivent la priorité décrite en 3.1. La chaîne cible suit :
`--channel` > `channel` du JSON > `[upload].channel` > chaîne principale.

### 5.3 Chaîne principale et chaînes secondaires

Odysee ne fournit pas de champ « chaîne principale ». Le programme considère la
chaîne **la plus ancienne** comme principale. Pour forcer :

```bash
python3 odysee_tus_upload.py --list-channels
python3 odysee_tus_upload.py video.mp4 --metadata video.upload.json \
    --channel "@le-gang-des-replays"
```

Autres sélecteurs : `--channel-index 2`, `--channel-id CLAIM_ID`,
`--odysee-channel-id CLAIM_ID`.

### 5.4 Vignettes

Deux possibilités :

- `--thumbnail-file image.jpg` ou `thumbnail_path` dans le JSON : le fichier
  est envoyé sur `thumbs.odycdn.com` (limite **5 Mio**) et l'URL publique est
  utilisée ;
- `--thumbnail-url https://…` : URL déjà hébergée.

### 5.5 Options principales

| Option | Rôle |
|---|---|
| `--metadata JSON` | métadonnées de préparation |
| `--config TOML`, `--env-file FICHIER` | configuration explicite |
| `--title`, `--name`, `--description` | surchargent le JSON |
| `--tag`, `--language`, `--bid`, `--license` | surchargent le JSON |
| `--channel`, `--channel-index`, `--channel-id` | sélection de chaîne |
| `--thumbnail-file`, `--thumbnail-url` | vignette |
| `--list-channels` | liste les chaînes et s'arrête |
| `--dry-run` | login + sélection + validation, sans upload |
| `--json` | résultat JSON sur stdout |
| `--token-file`, `--no-token-cache` | cache de session |
| `--skip-email-check` | diagnostic uniquement |

### 5.6 Sortie

```text
Publication terminée.
  Claim ID   : <claim_id>
  URL LBRY   : lbry://@chaine#<channel_id>/<name>#<claim_id>
  URL web    : https://odysee.com/@chaine:<channel_id>/<name>:<claim_id>
  query_id   : <query_id>
  Upload TUS : https://.../v1/uploads/<upload_id>
```

`--json` produit un objet pur sur stdout (progression sur stderr) contenant
notamment `video`, `claim_id`, `permanent_url`, `web_url`, `query_id`,
`upload_url`, `channel`, `claim_name`, `title`, `description`, `tags`,
`license`, `bid` et `thumbnail_url`.

Le cache de session est stocké dans
`~/.config/odysee-tus-upload/auth.json` (mode `0600`) et ne contient **jamais**
le mot de passe.

---

## 6. Exemple complet

```bash
# 1. Préparer : profil détecté, titre/description/tags/vignette, MP4
python3 odysee_prepare_upload.py "/data/cpva-12-03-2026.mkv"

# 2. Vérifier le résultat sans publier
python3 odysee_tus_upload.py \
    "/data/cpva-12-03-2026.mp4" \
    --metadata "/data/cpva-12-03-2026.upload.json" \
    --dry-run

# 3. Publier
python3 odysee_tus_upload.py \
    "/data/cpva-12-03-2026.mp4" \
    --metadata "/data/cpva-12-03-2026.upload.json"
```

Avec le paquet installé :

```bash
odysee-prepare video.mkv
odysee-upload video.mp4 --metadata video.upload.json
```

---

## 7. Mode OdyseeSync

Le mode historique reste disponible et ne publie pas de claim :

```bash
python3 odysee_tus_upload.py --odysync \
    --video video.mp4 \
    --video-id dQw4w9WgXcQ \
    --channel "Ma chaîne" \
    --wait 600 \
    --wait-published 1800
```

Il fabrique un ZIP avec manifeste, l'envoie au TUS Receptacle, vérifie les
checksums et suit les statuts Receptacle/IAPI. Le `remote_id` retourné est
l'identifiant d'upload TUS, **pas** un `claim_id` : la publication est réalisée
par le backend OdySync/Receptacle.

Autres commandes utiles :

```bash
# Vérifier les capabilities du serveur TUS
python3 odysee_tus_upload.py --check-server

# Fabriquer et valider le ZIP sans uploader
python3 odysee_tus_upload.py --package-only --video video.mp4 --video-id ID

# Lister les chaînes IAPI
python3 odysee_tus_upload.py --odysync --list-channels
```

`--zip` est réservé à ce mode ; le mode publication envoie un MP4 brut.

---

## 8. Tests

Les tests sont hors ligne et ne nécessitent ni compte Odysee ni ffmpeg :

```bash
python3 -m unittest discover -s tests -v
```

Ils couvrent la fusion de configuration, les profils, les titres, les
licences, les noms de claim, la compatibilité des flux, l'encodage TUS, les
manifestes OdyseeSync et l'extraction des résultats de publication.

---

## 9. Sécurité

- `.env`, `config.toml` et `config.toml.local` sont ignorés par Git.
- Le cache de session ne contient jamais le mot de passe et est créé en `0600`.
- Les identifiants sont lus depuis l'environnement en priorité.
- Les fichiers de métadonnées et d'état sont écrits de façon atomique.
- Ne publiez que des contenus dont vous détenez les droits et respectez les
  conditions d'utilisation d'Odysee.

---

## 10. Dépannage

| Symptôme | Cause / solution |
|---|---|
| `identifiants Odysee manquants` | renseigner `ODYSEE_EMAIL`/`ODYSEE_PASSWORD`, `.env` ou `[user]` |
| `email non vérifié` | vérifier l'email du compte Odysee |
| `la vidéo doit être au format .mp4` | lancer d'abord `odysee_prepare_upload.py` |
| `ffmpeg introuvable` | installer ffmpeg et vérifier le `PATH` |
| `aucun profil pour …` | corriger `identifier`, utiliser `--profile` ou `--require-profile` |
| vignette introuvable | vérifier `[files].thumbnail_path` et le nom dans le profil |
| `nom de claim invalide` | 1 à 40 caractères `a-z`, `0-9`, `-` |
| `HTTP 401/403` | session expirée : supprimer le cache ou utiliser `--no-token-cache` |
| publication `pending` très longue | `--publish-timeout`, `--publish-interval` |
| upload interrompu | relancer : le mode publication n'a pas de reprise |

---

## 11. Limites connues

- Le mode publication dépend d'endpoints web internes (`asynqueries`,
  `uploads-v4`) qui peuvent évoluer sans préavis.
- La chaîne « principale » est une heuristique (la plus ancienne) : vérifier
  avec `--list-channels` ou forcer la chaîne.
- L'authentification, l'upload TUS et l'envoi de vignette ont été validés avec
  un compte réel ; après publication, vérifier le `claim_id` et l'URL web
  retournés, puis l'apparition effective du claim dans l'index Odysee.
- Pas de reprise d'upload dans le mode publication ; un upload interrompu doit
  être relancé.
- La préparation ne publie rien et ne vérifie pas les droits sur le contenu.
- `price = true` n'est pas géré : le claim est publié sans paywall.
- Le rendu de certains titres ou descriptions reste dépendant du nom de
  fichier et du profil : utiliser `--dry-run --json` pour contrôler avant
  l'upload.
- Respecter les conditions d'utilisation d'Odysee et les droits des contenus.

---

## 12. Licence

MIT. Voir [LICENSE](LICENSE).
