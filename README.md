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

## Amélioration et compression (`dcim-postprocess`)

Commande à lancer après l'import, sur les fichiers déjà présents : **toutes les photos deviennent des AVIF** (EXIF conservé,
orientation appliquée aux pixels) et **toutes les vidéos des WebM** (VP9 + Opus). Pour les appareils dont le profil porte
`enhance = true` (par défaut la caméra 3D DVC), des traitements ordinaires sont appliqués avant compression :

1. niveaux : point noir / blanc estimés sur la photo (ou sur 8 images d'une vidéo, pour ne pas scintiller), étirement linéaire ;
2. saturation ×1,25 (atténuée dans les hautes lumières) ;
3. désembuage par Richardson-Lucy, photos seulement (8 itérations, σ 1,2 pixel affiché) ;
4. netteté (masque flou sur la luminance, avec seuil contre le bruit).

Aucun de ces traitements n'est propre à la stéréo ; seule la géométrie compte : dans un fichier `.3D.HSBS` les pixels sont
deux fois plus fins en largeur, donc les noyaux de flou sont deux fois plus étroits en x.
Le fichier AVIF/WebM remplace l'original après vérification ; la base SQLite garde le sha256 d'origine et reçoit le nouveau
chemin, la nouvelle taille et le nouveau hash, si bien que l'importeur reconnaît toujours les fichiers de la carte.

```
pip install -e '.[postprocess]'            # numpy, Pillow, scipy ; ffmpeg doit être dans le PATH
cp -a ~/Images/Photos ~/Images/Photos.sauvegarde && cp -a ~/Videos ~/Videos.sauvegarde
dcim-postprocess --dry-run                 # liste ce qui sera fait
dcim-postprocess                           # photos : ~/Images/Photos, vidéos : ~/Videos (chemins de la configuration)
```

Options : `--no-enhance`, `--enhance-profile NOM`, `--enhance-all`, `--no-photos`, `--no-videos`, `--keep-originals`,
`--quality` (AVIF, 60) et `--crf` (VP9, 33) ; la configuration accepte `[postprocess] avif_quality / webm_crf`.
Un fichier dont l'AVIF/WebM existe déjà est ignoré, et l'amélioration ne s'applique donc qu'une fois.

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
