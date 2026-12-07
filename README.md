# dcim-import

Copie les photos et vidéos des cartes/appareils montés sous Linux vers une arborescence datée,
avec gestion de la 3D side-by-side, puis propose de vider la carte — uniquement des fichiers
copiés **et vérifiés**.

```
~/Images/Photos/AAAA/MM/JJ/HH_MM_SS[.3D.HSBS].ext
~/Videos/AAAA/MM/JJ/HH_MM_SS[.3D.HSBS].ext
```

Python ≥ 3.11, bibliothèque standard uniquement. `ffprobe` est facultatif (détection 3D dans les
métadonnées des vidéos d'un appareil sans profil).

## Installation et usage

```bash
pip install .            # ou : PYTHONPATH=src python3 -m dcim_import
dcim-import --dry-run    # simulation : affiche le plan sans rien modifier
dcim-import              # import, puis proposition de vider la carte
```

| Option | Effet |
|---|---|
| `--dry-run` | affiche le plan, ne copie ni ne supprime rien |
| `--since DATE` | ignore les photos/vidéos antérieures à `AAAA-MM-JJ` (ou `AAAA-MM-JJ HH:MM[:SS]`) : ni copiées, ni supprimées de la carte |
| `--no-delete` | ne propose pas de vider la carte |
| `-y`, `--yes` | répond oui à la suppression ; ignore la correction d'horloge (mode non interactif) |
| `--source RACINE` | traite cette carte (qui contient `DCIM/`) au lieu de la détection automatique |
| `--config FICHIER` | configuration (défaut : `~/.config/dcim-import/config.toml`) |
| `--db FICHIER` | base SQLite (défaut : `~/.dcim-import.db`) |
| `--log FICHIER` | journal (défaut : `~/.dcim-import.log`) |
| `--init-config` | écrit la configuration par défaut pour l'éditer |
| `--no-ffprobe` | n'utilise pas ffprobe |

## Téléphones Android (MTP)

Un téléphone Android n'est pas un disque : il se branche en MTP, sans point de montage sous
`/media` ni périphérique bloc. Sous GNOME, Xfce, Cinnamon… gvfs l'expose dans
`/run/user/UID/gvfs/mtp:host=…/<stockage>/DCIM` (une entrée par stockage : mémoire interne,
carte SD), et `dcim-import` les détecte automatiquement.

1. Branchez le téléphone et **déverrouillez-le**.
2. Dans la notification USB, choisissez **Transfert de fichiers** (et non « Charge seule »).
3. Ouvrez-le une fois dans le gestionnaire de fichiers, ou montez-le en ligne de commande :
   `gio mount -li` (liste) puis `gio mount mtp://…`.
4. `dcim-import --dry-run`, puis `dcim-import`.

Notes :
- L'identité USB est retrouvée depuis le nom de l'hôte gvfs (`[usb:bus,périphérique]` ou
  `MARQUE_MODÈLE_SÉRIE`) : un profil `usb_id` ou `exif_make` fonctionne comme pour un appareil
  photo. Un téléphone sans profil est copié en 2D.
- Seul `DCIM/` est parcouru (`Camera/`, etc.). Captures d'écran, WhatsApp… sont hors de `DCIM`
  et ne sont pas importées. Les miniatures et la corbeille Android (fichiers cachés) sont ignorées.
- Copie et contrôle SHA-256 passent par MTP : c'est plus lent qu'une carte SD. La suppression
  suit la même règle que pour une carte (fichiers copiés et vérifiés seulement).
- Avec `jmtpfs`, `simple-mtpfs` ou `aft-mtp-mount` (montage FUSE où vous voulez), utilisez
  `--source <point de montage>/<stockage>` ; l'identité USB n'est alors pas détectée.
- Mode PTP (`gphoto2:host=…`) : détecté de la même façon.

## Déroulement

1. **Détection** des volumes `/media/$USER/*` et `/run/media/$USER/*` contenant un dossier `DCIM`
   (casse ignorée), et de l'identité USB de l'appareil lue dans sysfs.
2. **Inventaire** : seules les extensions médias connues sont retenues. Tout le reste (un `.docx`
   oublié, `System Volume Information`, fichiers cachés…) est ignoré et jamais touché.
3. **Date de prise de vue** : EXIF → champs `ICRD`/`ICRT` des AVI → `creation_time` (ffprobe) →
   date du fichier en dernier recours.
4. **Contrôle de l'horloge** : si le fichier le plus récent a plus de 90 jours (ou est dans le
   futur), le programme demande sa vraie date. Le décalage obtenu est appliqué à tous les
   fichiers de la session : nom, dossier, dates EXIF / AVI de la **copie** (réécrites en place,
   sans recompression) et date du fichier. Rien n'est mémorisé d'une session à l'autre.
   **Date de départ** (`--since`) : comparée à la date *après* correction d'horloge, borne incluse.
   Les fichiers plus anciens sont ignorés complètement : jamais copiés, jamais proposés à la
   suppression, même s'ils sont déjà dans le journal.
5. **Copie** vers un fichier `.part`, vérification SHA-256 de la copie, puis renommage atomique.
   Collisions (même seconde) : `HH_MM_SS_1.ext`, `_2`… ; contenu identique : ignoré.
6. **Journal SQLite** : l'identité d'un fichier est le SHA-256 de son contenu d'origine, ce qui
   reste vrai même si ses dates ont été corrigées. Les noms `FILE0001` se répètent d'une carte à
   l'autre, ils ne servent donc jamais d'identité.
7. **Vidage de la carte** (après confirmation) : un fichier n'est supprimé que si la source n'a
   pas changé, que son contenu correspond au journal et que sa copie existe toujours.

## Configuration et profils 3D

Le suffixe 3D suit la convention Kodi/Emby (`.3D.` + `HSBS`, `HTAB`, `FSBS`, `FTAB`).
Pour chaque fichier :

1. **l'indication du fichier** prime : métadonnées vidéo (« Stereo 3D » vu par ffprobe), sinon
   jeton `3D` + `SBS`/`TAB` déjà présent dans le nom ;
2. sinon le **suffixe du profil** de l'appareil ;
3. sinon rien (2D, copie silencieuse ; le journal garde les identifiants et un bloc de profil prêt
   à coller).

Si le fichier et le profil se contredisent, le fichier l'emporte et un avertissement est affiché.

```toml
[[profile]]
name = "Caméra 3D DVC (Ambarella)"
suffix = ".3D.HSBS"

  [[profile.match]]          # branchée en USB (carte et mémoire interne)
  usb_id = "0d64:5566"

  [[profile.match]]          # photo lue depuis un lecteur de cartes
  exif_make = "DVC"
  exif_software = "DVX5F9*"
```

Dans un bloc `[[profile.match]]`, toutes les clés doivent correspondre (ET) ; plusieurs blocs sont
des alternatives (OU). Clés : `usb_id`, `usb_vendor`, `usb_product`, `exif_make`, `exif_model`,
`exif_software` (jokers `*` et `?`). Sans `suffix` : appareil 2D.

Limite connue : une vidéo AVI d'un appareil lue dans un lecteur de cartes (sans identifiant USB)
n'a aucune métadonnée d'appareil et ne peut pas être rattachée à un profil.

## Post-traitement et compression

Chaque fichier suit la même chaîne, à l'import comme sur les fichiers déjà présents :

```
copie vérifiée (SHA-256) → [post-traitement du profil] → compression → nom définitif + indexation SQLite
```

Rien n'est supprimé sur la carte, et la base n'est renseignée, qu'une fois la chaîne entièrement réussie (un échec laisse
la carte intacte et ne laisse aucun fichier de travail).

**Compression globale** (tous les fichiers, section `[compression]` de la configuration) : `photo = "avif"` (Pillow ≥ 11.3,
EXIF conservé, orientation appliquée aux pixels) et `video = "mp4"` (H.264 High niveau 4.1 + AAC, ffmpeg avec libx264) ; `"none"` désactive. Le MP4 est choisi parce que les
puces graphiques (même anciennes) décodent le H.264 matériellement, alors que le VP9 (`video = "webm"`, VP9 + Opus) retombe
sur le processeur seul et peut saccader sur un vieux portable. `video_crf` : mp4 0–40 (défaut 32, 28 = environ 2× plus gros),
webm 0–63 (défaut 45) ; une valeur de WebM (45) est refusée pour le mp4.
Le nom définitif porte l'extension finale (`HH_MM_SS[.3D.HSBS].avif`) ; la base garde le sha256 de l'original (identité)
et reçoit chemin, taille et hash du fichier final.

**Post-traitement par appareil** (facultatif, dans le profil) : `photo_postprocess` / `video_postprocess` sont des
commandes lancées sur chaque fichier de l'appareil, avec `{in}` (fichier copié), `{out}` (à produire : `.png` pour une
photo, `.nut` pour une vidéo) et `{suffix}` (ex. `.3D.HSBS`). Le programme ne connaît ni dossier, ni base, ni compression.
`sample-postprocess/enhance-media` en est un exemple (niveaux, saturation, désembuage Richardson-Lucy pour les photos,
netteté) : copiez-le dans `~/.local/bin` (dépendances : `python3-numpy python3-pil python3-scipy ffmpeg`).

```toml
[compression]
photo = "avif"
video = "mp4"
video_crf = 32

[[profile]]
name = "Caméra 3D DVC (Ambarella)"
suffix = ".3D.HSBS"
photo_postprocess = "enhance-media --suffix={suffix} {in} {out}"
```

**Fichiers déjà importés** : `dcim-import --reprocess DOSSIER…` applique la chaîne récursivement (profil : celui de la base,
sinon celui dont le suffixe 3D est dans le nom du fichier, sinon compression seule). Un fichier déjà au format final est
ignoré, la commande peut donc être relancée sans risque ; `--dry-run` liste le plan, `--keep-originals` garde les originaux.

## Développement

```bash
pip install -e '.[dev]'
pytest
```

Les tests fabriquent de fausses cartes (JPEG et AVI minimaux, aux mêmes structures d'octets que les
fichiers réels) et couvrent notamment : la correction d'horloge, les collisions, la détection
d'appareil via une fausse arborescence sysfs et le fait qu'un fichier non média survive au vidage.

## Licence

MIT.
