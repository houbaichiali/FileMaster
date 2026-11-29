# PROJECT_PROGRESS — FileMaster

**État : V2 livrée** (V1 + tableurs, PDF→DOCX avec vrais tableaux, flux Conversion → Compression).

## V2 — terminé et testé
| Fonctionnalité | Tests exécutés |
|---|---|
| Tableurs CSV/TSV/XLS/XLSX/ODS : 20 paires, formules, styles, fusions, largeurs/hauteurs, formats, multi-feuilles, encodages/délimiteurs CSV, gros fichiers en flux, erreurs, sécurité | `tests/test_spreadsheet.py` (+ validation croisée LibreOffice : il ouvre nos ODS/XLS et calcule les formules traduites) |
| PDF → DOCX : tableaux simples/complexes/fusionnés/multi-pages/sans bordures, texte + tableaux, document mixte (titres, puces, gras/italique, image), PDF numérisés (OCR) | `tests/test_pdf_docx.py` : inspection du XML Word (`gridSpan`, `vMerge`, `shd`, `tcBorders`, `tblGrid`, `trHeight`, `tblHeader`) + aller-retour LibreOffice (DOCX → PDF → détection de tableaux) |
| Conversion → Compression : Télécharger direct, Compresser → page Compression avec le fichier déjà chargé, pas de ré-envoi, compression manuelle, résultat téléchargeable, états chargement/erreur, bouton grisé si non compressible, restauration après rechargement | `tests/test_adopt.py` (backend, 10) + `src/test/workflow.test.tsx` (frontend, 10) |
| Non-régression V1 | les 58 tests backend et 26 tests frontend de la V1 passent toujours |

Totaux : **backend 123 passés / 5 ignorés** (paires de même format) · **frontend 37 passés** · `tsc --noEmit` OK · `vite build` OK · contrôle bout en bout via le proxy HTTP (PDF à tableau fusionné → DOCX, XLSX → ODS, PNG → JPG → transfert → compression → téléchargement).

## Non exécuté dans cet environnement
- **Playwright** : 2 nouveaux scénarios E2E écrits (flux Compresser, tableur) mais, comme les 5 de la V1, **non exécutés** (aucun navigateur téléchargeable ici).
- **Docker / Compose** : Tesseract ajouté aux images, **non construites** (Docker indisponible ici).
- **Rendu visuel** : l'interface n'a pas été affichée dans un navigateur ; les nouveaux écrans sont validés par tests de composants uniquement.
- **Microsoft Word / Excel réels** : jamais utilisés ; la fidélité est vérifiée par inspection du XML, par openpyxl/xlrd/xlwt et par LibreOffice (oracle indépendant).

## Limites connues
Voir README (« Limites connues »). Principales : fidélité PDF→DOCX par flux (pas de mise en page libre au point près), tableaux sans bordures ni alignement non détectés, OCR dépendant de la qualité du scan (sans redressement automatique), XLS → autres : valeurs calculées seulement, Compresser indisponible pour DOCX/TXT/tableurs/ZIP.

## Prochaines actions suggérées
1. `npx playwright install chromium && npm run test:e2e` ; `docker compose up --build` ; passage manuel (3 langues, 2 thèmes, mobile).
2. Essayer avec **vos vrais PDF** (le moteur est validé sur des documents de référence construits ; les PDF réels sont plus variés) et nous remonter les cas qui s'écartent.
3. Authentification + limitation de débit avant toute exposition publique.
