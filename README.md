# FileMaster

Application web de **conversion, compression et édition de fichiers** (images, documents, audio, vidéo).
Interface « verre dépoli » strictement monochrome (mode clair *nuage blanc*, mode sombre *fumée*), en **français, anglais et arabe (RTL réel)**.

- **Frontend** : React 18, TypeScript, Vite, Tailwind CSS, React Router, Framer Motion, Lucide, React Easy Crop, WaveSurfer.js, i18next
- **Backend** : Python 3.12, FastAPI, Pydantic, Pillow, PyMuPDF, python-docx, FFmpeg / FFprobe
- **Tests** : Pytest, Vitest + React Testing Library, Playwright
- **Infra** : Docker, Docker Compose, variables d'environnement

## Fonctionnalités

| Domaine | Ce qui est implémenté |
|---|---|
| Conversion | Images JPG/PNG/WEBP/BMP/TIFF · **Tableurs CSV/TSV/XLS/XLSX/ODS (toutes les paires)** · PDF→TXT/DOCX · DOCX→PDF/TXT · TXT→PDF/DOCX · **MD/HTML/RTF/ODT/DOC→PDF/DOCX/TXT** · Audio MP3/WAV/AAC/FLAC/OGG/M4A · Vidéo MP4/MOV/WEBM/MKV · extraction de la bande son d'une vidéo |
| Organiser les fichiers | Jusqu’à 50 fichiers par opération. PDF : fusion, extraction de pages et division en fichiers. Tableurs CSV/TSV/XLS/XLSX/ODS : assemblage vertical ou côte à côte (avec séparateur facultatif), confirmation et alignement si les en-têtes diffèrent, détection des tableaux séparés par des lignes/colonnes vides, export par feuille ou par fichier, division par plages. Les fichiers séparés sont regroupés dans un ZIP. |
| Fichiers texte | **Fusion** de formats différents (TXT, MD, HTML, XML, JSON, RTF, ODT, DOC, DOCX, CSV, TSV + PDF) en **un seul** fichier TXT, DOCX ou PDF — ordre libre, séparateurs (ligne vide, saut de page, texte personnalisé), titres/listes/tableaux/images (via LibreOffice quand il est installé) et liens conservés, plan explicite avant traitement de ce qui change. **Découpage** : lignes, caractères, mots, paragraphes, taille maximale, plages personnalisées, titres (Markdown/HTML/DOCX…) ; JSON et XML restent **valides** (tableau découpé en tableaux, éléments regroupés sous la racine d'origine) ; DOCX/ODT/DOC/RTF découpés aux titres ou par plages de paragraphes ; résultats multiples en ZIP dans un dossier dédié. Encodages Notepad gérés : UTF-8, UTF-8 BOM, UTF-16, ANSI (cp1252). |
| PDF → DOCX | Les tableaux deviennent de **vrais tableaux Word modifiables** (cellules fusionnées horizontales/verticales, largeurs, hauteurs, bordures, couleurs de fond, alignements, tableaux sur plusieurs pages avec en-tête répété) ; titres, paragraphes mis en forme, puces et images conservés ; **OCR** (Tesseract) pour les pages numérisées |
| Conversion → Compression | Après une conversion : **Télécharger** (direct) ou **Compresser** (redirige vers la page Compression avec le fichier converti déjà chargé, sans nouvel envoi ; la compression ne démarre que sur votre demande) |
| Compression | 4 niveaux (faible → maximale) pour images, PDF, audio, vidéo ; **fichiers texte : empaquetage ZIP en flux (taille illimitée, mémoire constante)** ; qualité, redimensionnement, débit, résolution, codec (H.264/H.265/VP9), format de sortie ; **taille cible** (best effort, non garantie) ; tailles avant/après et % gagné |
| Éditeur d'images | Recadrage (react-easy-crop) avec ratios 1:1, 4:3, 16:9, 9:16, 3:2, original ou largeur×hauteur personnalisées, zoom, rotation libre, retournement H/V, redimensionnement, qualité, aperçu en direct |
| Éditeur audio | Mode simple (champs début/fin, lecture de la sélection) · mode avancé (forme d'onde WaveSurfer, poignées glissables, zoom, position) |
| Éditeur vidéo | Mode simple · mode avancé (timeline interactive, poignées glissables, tête de lecture, zoom, boutons « début/fin ici ») — la découpe est réalisée par FFmpeg côté serveur |
| Général | Aperçu avant téléchargement, progression réelle (FFmpeg), fichiers récents, réglages, thème persistant sans flash, langue persistante |

Seules les conversions **réellement implémentées et testées** sont proposées pour un fichier donné (`GET /api/formats`).

## Démarrage rapide

### Prérequis
Python ≥ 3.11, Node.js ≥ 20, **FFmpeg + FFprobe** dans le `PATH`, et **Tesseract** (+ langues `fra`, `eng`, `ara`) pour l'OCR des PDF numérisés (`sudo apt install tesseract-ocr tesseract-ocr-fra tesseract-ocr-ara`) ; sans lui, les pages numérisées sont insérées comme images avec un avertissement
(`sudo apt install ffmpeg` · `brew install ffmpeg` · `choco install ffmpeg`).

### Développement
```bash
./scripts/dev.sh                      # lance backend :8000 et frontend :5173
# ou à la main :
cd backend  && pip install -r requirements.txt && uvicorn app.main:app --reload
cd frontend && npm install && npm run dev      # http://localhost:5173 (proxy /api -> :8000)
```

### Docker
```bash
cp .env.example .env
docker compose up --build             # http://localhost:8080 (nginx + API)
# image unique (FastAPI sert aussi le frontend) :
docker build -t filemaster . && docker run -p 8000:8000 filemaster
```

### Production (sans Docker)
```bash
cd frontend && npm ci && npm run build            # génère frontend/dist
FILEMASTER_STATIC_DIR=$PWD/dist uvicorn app.main:app --app-dir ../backend --host 0.0.0.0 --port 8000
```
Placez un reverse proxy HTTPS devant (voir `frontend/nginx.conf`). **L'application n'a pas d'authentification** : à exposer sur un réseau privé, ou derrière votre propre couche d'authentification et de limitation de débit.

## Variables d'environnement

| Variable | Défaut | Rôle |
|---|---|---|
| `FILEMASTER_FILE_TTL_MINUTES` | 60 | Durée de vie des fichiers temporaires |
| `FILEMASTER_FFMPEG_TIMEOUT_S` | 900 | Délai maximal d'un traitement FFmpeg |
| `FILEMASTER_MAX_WORKERS` | 2 | Traitements simultanés |
| `FILEMASTER_CORS_ORIGINS` | localhost | Origines autorisées (liste séparée par des virgules) |
| `FILEMASTER_WORK_DIR` | dossier temp système | Dossier de travail temporaire |
| `FILEMASTER_OCR_LANGS` | `fra+eng+ara` | Langues OCR (limitées à celles installées) |
| `FILEMASTER_OCR_DPI` / `FILEMASTER_OCR_MAX_PAGES` | 300 / 100 | Résolution et nombre maximal de pages OCR |
| `FILEMASTER_SPREADSHEET_STREAM_MB` | 8 | Au-delà, les tableurs XLSX/ODS sont convertis en flux (valeurs seules) |
| `FILEMASTER_SOFFICE_PATH` | `soffice` | Binaire LibreOffice (meilleure fidélité DOC/RTF/ODT ; repli interne documenté sinon) |
| `FILEMASTER_SOFFICE_TIMEOUT_S` | 300 | Délai maximal d'une conversion LibreOffice |
| `FILEMASTER_MAX_OFFICE_MB` | 512 | Garde-fou mémoire pour les documents Office (DOCX/ODT/DOC/RTF) en fusion/découpage — ajustable à l'infrastructure |
| `FILEMASTER_MAX_STRUCTURED_MB` | 512 | Garde-fou mémoire pour l'analyse JSON/XML complète — ajustable à l'infrastructure |
| `FILEMASTER_STATIC_DIR` | vide | Si défini, l'API sert ce frontend compilé |
| `VITE_BACKEND_URL` | `http://127.0.0.1:8000` | Cible du proxy de développement |

Les téléversements n'ont pas de plafond de taille configuré par File Master. Les transferts volumineux passent par blocs reprenables ; ils nécessitent assez d'espace disque temporaire sur le serveur. Les traitements peuvent aussi être limités par les capacités du format et les ressources de la machine.

## Tests
```bash
cd backend  && pip install -r requirements-dev.txt && pytest          # 123 tests (FFmpeg requis ; LibreOffice/Tesseract optionnels pour certains)
cd frontend && npm test                                               # 37 tests Vitest
cd frontend && npx playwright install chromium && npm run test:e2e    # E2E (backend + frontend démarrés automatiquement)
```

## Structure
```
backend/app/  api/ (routes, schémas) · core/ (config, formats, sécurité, erreurs)
              processors/ (image, document, pdf_layout + pdf_docx, spreadsheet/, audio, video) · services/ (jobs, operations) · utils/ (ffmpeg, storage)
backend/tests/
frontend/src/ components/ (Glass*, upload, aperçu…) · pages/ · features/ (éditeurs) · hooks/ · services/ (API)
              locales/{fr,en,ar}/translation.json · i18n/ · styles/ · utils/ · test/
frontend/e2e/ · docs/ · scripts/ · docker-compose.yml · Dockerfile
```
Voir `docs/ARCHITECTURE.md` pour l'API et les choix techniques.

## Sécurité (résumé)
Format déterminé par le **contenu** (signatures) et cohérent avec l'extension — le nom et le type MIME envoyés par le navigateur ne sont jamais crus · limite de taille en flux · noms nettoyés, identifiants de fichiers en hexadécimal strict (pas de traversée de chemin) · un dossier isolé par fichier/traitement, nettoyage automatique (TTL) et suppression après échec · FFmpeg appelé **sans shell**, arguments en liste, avec délai maximal · aucune erreur interne ni chemin serveur renvoyé (codes d'erreur traduits côté interface) · en-têtes `nosniff`, `X-Frame-Options`, aperçus servis avec `Content-Security-Policy: sandbox` (sauf PDF) · CORS configurable · aucun secret dans le code ; `.env` ignoré par Git.

## Limites connues
**Tableurs**
- CSV/TSV ne contiennent qu'une feuille : un classeur multi-feuilles est livré en **ZIP** (un fichier par feuille). Les valeurs sont typées avec prudence : `00123`, numéros de téléphone, entiers de plus de 15 chiffres et textes commençant par `=` restent du **texte** (jamais une formule exécutée).
- **XLS** : limité à 65 536 lignes × 256 colonnes (erreur explicite au-delà). Le lecteur XLS (xlrd) ne donne pas accès au texte des formules : XLS → XLSX/ODS conserve les **valeurs calculées** (avertissement affiché) ; XLSX/ODS → XLS écrit bien les formules. Les écrivains XLS n'ont pas de cache de résultat : Excel/LibreOffice recalculent à l'ouverture.
- Conservés : valeurs, types (nombres, dates, heures, booléens, erreurs), formules (XLSX↔ODS traduites), feuilles multiples, gras/italique/souligné, couleurs, polices, remplissages, bordures, alignements, retour à la ligne, formats numériques/dates courants, cellules fusionnées, largeurs de colonnes, hauteurs de lignes. **Non conservés** : graphiques, images, mises en forme conditionnelles, validations de données, liens, couleurs « thème » d'Office (non résolues), volets figés.
- Au-delà de 8 Mo (XLSX/ODS), conversion **en flux** (mémoire plate, ≈ 90 Mo de pointe mesurés pour 3 M de cellules ; 25 à 70 s pour 300 000 lignes × 10 colonnes) : valeurs uniquement, sans styles ni formules (avertissement affiché).

**PDF → DOCX**
- Reconstruction par flux : titres, paragraphes, puces, images en ligne et vrais tableaux. Pas de reproduction au point près des mises en page libres : textes en colonnes multiples réordonnés par heuristique simple, zones de texte flottantes, formes vectorielles, notes de bas de page et formules ne sont pas reproduits. Les polices absentes sont substituées par Word.
- Tableaux : détectés quand ils ont des bordures (vectorielles ou lignes d'un scan) ou des colonnes nettement alignées ; un tableau sans aucune bordure ni alignement régulier n'est pas détecté. Les cellules fusionnées sont déduites des bordures manquantes.
- **OCR** : qualité dépendante du scan (résolution, inclinaison — **pas de redressement automatique** —, contraste). Vérifiez chiffres et caractères spéciaux. Texte arabe/RTL de PDF : extrait tel que stocké dans le PDF (l'ordre visuel peut nécessiter une relecture).
- DOCX → PDF : rendu du texte et de la structure (titres, gras/italique/souligné, alignement, tableaux) ; images, en-têtes/pieds de page et polices personnalisées non reproduits. PDF arabe généré : lettres liées, paragraphe aligné à gauche.

**Fichiers texte (fusion / découpage)**
- La fidélité dépend du format source et de la sortie choisie : vers **TXT**, les images et la mise en forme sont abandonnées (annoncé dans le plan avant traitement) ; vers **DOCX/PDF**, DOC/RTF/ODT passent par LibreOffice quand il est installé (images et mise en forme conservées) et sinon par les lecteurs internes simplifiés (avertissement affiché). MD et HTML sont analysés par des lecteurs dédiés (titres, listes, tableaux, gras/italique, liens, images en données URI).
- Découpage par taille : les coupures se font de préférence à une frontière de ligne ; une ligne plus longue que la limite est coupée en son milieu. Les fragments JSON/XML bruts (hors tableau/éléments) ne sont produits qu'avec l'option « coupure brute » et un avertissement.
- La fusion lit les documents Office entièrement en mémoire : au-delà de `FILEMASTER_MAX_OFFICE_MB` (512 Mo par défaut), l'opération est refusée avec une erreur explicite (garde-fou mémoire, pas un plafond arbitraire). Les gros fichiers texte en sortie TXT sont traités en flux sans cette limite.
- DOC page par page : la pagination d'un DOCX dépend du moteur de rendu et des polices, elle n'est donc **pas** proposée comme critère de découpage (titres et plages de paragraphes le sont).

**Flux Conversion → Compression**
- Le bouton **Compresser** est actif pour les formats compressibles (images JPG/PNG/WEBP/TIFF, PDF, audio, vidéo) ; pour les documents texte (DOCX, TXT, MD, HTML, XML, JSON, RTF, ODT, DOC) il propose l'**empaquetage ZIP en flux** (mémoire constante quelle que soit la taille) ; pour les tableurs et ZIP il reste grisé avec une explication (Télécharger reste disponible). Le fichier transféré reste sur le serveur (lien physique, aucune copie dans le navigateur) et suit la même durée de vie que les autres fichiers, **prolongée à chaque utilisation** ; il est retrouvé après un rechargement de page tant qu'il n'a pas expiré.

**Général**
- Compression : le gain dépend du contenu ; l'empaquetage ZIP des fichiers texte réduit surtout le texte répétitif ; WAV/FLAC (sans perte) ne se réduisent que par ré-échantillonnage ; la **taille cible** est une approximation (statut « atteinte / non atteinte » affiché).
- « Recadrage libre » = ratio personnalisé (largeur × hauteur saisies) : react-easy-crop n'offre pas de rectangle totalement libre.
- TIFF ne s'affiche pas dans l'éditeur d'images (aucun navigateur ne l'affiche) : convertissez-le d'abord.
- MOV/MKV peuvent ne pas être lisibles dans l'aperçu de certains navigateurs ; la découpe fonctionne quand même.
- La file de traitements est **en mémoire, dans un seul processus** : un redémarrage du serveur perd le suivi des traitements en cours. Pour plusieurs instances, prévoir un stockage/une file partagés.
- Encodage VP9/H.265 : lent sur CPU modeste (progression affichée).

## Dépôt GitHub
Aucun dépôt n'a été créé. Pour publier : `git init && git add . && git commit -m "feat: FileMaster" && git remote add origin <url> && git push -u origin main` (`.gitignore` exclut `.env`, `node_modules`, builds et fichiers temporaires).
