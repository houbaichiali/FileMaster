# Architecture

## Flux
`upload` (flux, limite de taille, détection par signature, ffprobe/Pillow/PyMuPDF de validation) → `file_id`
→ `POST /api/{convert|compress|image/edit|trim}` → `job_id` (202) → file de traitements (thread pool)
→ `GET /api/jobs/{id}` (état + progression FFmpeg réelle) → `GET /api/jobs/{id}/preview|download`.

## API
| Méthode | Route | Rôle |
|---|---|---|
| GET | `/api/health` · `/api/formats` | état (FFmpeg) · matrice de conversions, limites, TTL |
| POST | `/api/upload` | multipart `file` → métadonnées (`format`, `kind`, `targets`, `info`) |
| GET/DELETE | `/api/files/{id}/preview` · `/api/files/{id}` | aperçu (Range supporté) · suppression |
| POST | `/api/convert` `{file_id,target}` | conversion |
| POST | `/api/compress` `{file_id,level,target_size_mb?,quality?,max_width?,max_height?,output_format?,bitrate_kbps?,resolution?,codec?,video_bitrate_kbps?}` | compression |
| POST | `/api/image/edit` `{file_id,crop?,rotate,flip_h,flip_v,resize?,output_format?,quality}` | recadrage/rotation/retournement/redimensionnement (ordre : retournement → rotation → recadrage → redimensionnement) |
| POST | `/api/trim` `{file_id,start,end,output_format?,precise}` | découpe audio/vidéo (`precise=false` : copie de flux sans réencodage) |
| GET | `/api/jobs/{id}` · `/download` · `/preview` | état, résultat, fichier |
| GET | `/api/files/{id}` | métadonnées d'un fichier source (restauration de session) |
| POST | `/api/jobs/{id}/adopt` | transforme la sortie d'un traitement terminé en fichier source (lien physique, **sans ré-envoi**) ; idempotent ; 415 si le format n'est pas pris en charge |

Erreurs : `{"error":{"code":"…","params":{…}}}` ; l'interface traduit chaque `code` (`errors.*` dans les 3 langues).

## Choix
- **Codes d'erreur plutôt que messages serveur** : pas de fuite d'informations, traduction côté client.
- **Rotation/recadrage** : les coordonnées de react-easy-crop (boîte englobante après rotation) correspondent à `Image.rotate(expand=True)` côté Pillow ; les retournements sont appliqués avant la rotation des deux côtés.
- **Timeline vidéo** : composant maison (pointer events + clavier, `role="slider"`), toujours en LTR même dans une page RTL.
- **Thème/langue** : script inline dans `index.html` appliqué avant le premier rendu (pas de flash) ; `dir`/`lang` mis à jour à chaque changement de langue.
- **Jobs en mémoire** (processus unique) : simple et sans dépendance ; voir limites dans le README.

## V2

### Tableurs (`processors/spreadsheet/`)
Modèle neutre (`model.py`) : `Workbook → Sheet → lignes de Cell(valeur, formule, Style)` + fusions, largeurs (caractères), hauteurs (points). Un lecteur et un écrivain par format (`csvio`, `xlsxio`, `xlsio`, `odsio`), donc N lecteurs + N écrivains au lieu de N² convertisseurs. Les lignes sont des générateurs : CSV, XLSX et ODS se lisent/écrivent **en flux** ; l'ODS est écrit en XML direct (corps dans un fichier temporaire pendant que le registre de styles se remplit) et lu par `iterparse`. `formula.py` traduit la syntaxe Excel ↔ OpenFormula (`of:=SUM([.A1:.B2];[$Feuille.C3])`) en respectant les chaînes littérales. Les chaînes ne sont jamais interprétées comme formules (`data_type='s'`). Sécurité : détection par signature, rejet des archives piégées (ratio/taille), erreurs `invalid_spreadsheet`.

### PDF → DOCX (`pdf_layout.py`, `pdf_docx.py`)
1. **Analyse de page** : texte au niveau des caractères (rawdict) → lignes ; tableaux = (a) `find_tables` de PyMuPDF avec bordures vectorielles, (b) `tables_from_segments` (grille déduite des segments : lignes d'un scan ou bordures dessinées en rectangles remplis ; fusions = bordures absentes), (c) colonnes alignées sans bordures (filtre anti-faux-positifs). Les lignes de texte sont découpées aux frontières **réelles** des cellules (jamais à l'intérieur d'une cellule fusionnée) avant attribution. Bordures/trames lues dans les dessins vectoriels.
2. **OCR** (pages sans texte) : rendu 300 dpi → détection des lignes de tableau (OpenCV) → effacement des lignes + normalisation du fond + Otsu → Tesseract (PDF recherchable) → même analyse que ci-dessus ; mots OCR regroupés en lignes coupées aux lignes verticales.
3. **Assemblage** : en-têtes/pieds répétés → en-tête/pied Word (numéro → champ `PAGE`) ; tableaux continués sur la page suivante (mêmes colonnes, ligne d'en-tête répétée) → **un seul** tableau Word avec `tblHeader` ; marges homogènes par taille de page ; écriture python-docx (`gridSpan`, `vMerge`, `tcBorders`, `shd`, `trHeight`, mise en page fixe).

### Transfert Conversion → Compression
`ResultCard` (résultat d'une conversion) → `POST /jobs/{id}/adopt` → nouveau `file_id` → `FileSession.setFile(meta, {from})` → `navigate('/compress')`. La session ne stocke que l'**identifiant** (sessionStorage) ; `GET /api/files/{id}` la restaure après rechargement. Expiration glissante : `read_meta`/téléchargements rafraîchissent la date du dossier, donc un fichier en cours d'utilisation n'est jamais balayé.
