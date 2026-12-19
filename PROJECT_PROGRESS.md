# PROJECT_PROGRESS — FileMaster

**État : V2 livrée ; corrections post-audit poussées sur `fix/post-audit-improvements`** (V1 + tableurs, PDF→DOCX avec vrais tableaux, flux Conversion → Compression, puis corrections, tests de régression et nettoyage issus de l'audit).

## V2 — terminé et testé
| Fonctionnalité | Tests exécutés |
|---|---|
| Tableurs CSV/TSV/XLS/XLSX/ODS : 20 paires, formules, styles, fusions, largeurs/hauteurs, formats, multi-feuilles, encodages/délimiteurs CSV, gros fichiers en flux, erreurs, sécurité | `tests/test_spreadsheet.py` (+ validation croisée LibreOffice : il ouvre nos ODS/XLS et calcule les formules traduites) |
| PDF → DOCX : tableaux simples/complexes/fusionnés/multi-pages/sans bordures, texte + tableaux, document mixte (titres, puces, gras/italique, image), PDF numérisés (OCR) | `tests/test_pdf_docx.py` : inspection du XML Word (`gridSpan`, `vMerge`, `shd`, `tcBorders`, `tblGrid`, `trHeight`, `tblHeader`) + aller-retour LibreOffice (DOCX → PDF → détection de tableaux) |
| Conversion → Compression : Télécharger direct, Compresser → page Compression avec le fichier déjà chargé, pas de ré-envoi, compression manuelle, résultat téléchargeable, états chargement/erreur, bouton grisé si non compressible, restauration après rechargement | `tests/test_adopt.py` (backend, 10) + `src/test/workflow.test.tsx` (frontend, 10) |
| Non-régression V1 | les 58 tests backend et 26 tests frontend de la V1 passent toujours |

À la livraison V2 : backend 123 passés / 5 ignorés · Vitest 37 passés · `tsc --noEmit` OK · `vite build` OK · contrôle bout en bout via le proxy HTTP.

## Phase post-audit — corrections, tests et nettoyage
| Correction | Garde-fou ajouté |
|---|---|
| `table_split` abandonnait silencieusement les lignes hors des plages demandées | avertissement `rows_outside_ranges` + tests de régression backend + traductions FR/EN/AR |
| Test oracle LibreOffice instable (l'ODS de référence n'était pas produit par LibreOffice) | le test génère l'ODS de référence avec LibreOffice avant de comparer |
| Sur mobile, le dock rognait des icônes de navigation et les cibles de focus pouvaient passer sous le dock | largeur minimale par icône retirée ; `scroll-padding-bottom` global pour arrêter défilements et focus au-dessus du dock |
| Dialogue « en-têtes différents » de l'organiseur non verrouillé par des tests | 2 tests Vitest : confirmation obligatoire avant fusion, options confirmées transmises telles quelles, fusion directe si en-têtes identiques |
| `scripts/test-e2e.mjs` ne résolvait l'interpréteur que pour Windows | résolution par plateforme (`.venv/Scripts/python.exe` sous Windows, `.venv/bin/python` sinon) |
| 15 rapports de tests obsolètes (logs d'échecs Windows) étaient commis dans le dépôt | fichiers supprimés ; `.gitignore` couvre désormais `frontend/.test-e2e-*.txt`, `frontend/.test-reports/`, `backend/*-report.txt` |

État actuel sur `fix/post-audit-improvements` : **backend 152 passés / 5 ignorés / 0 échoués** · **Vitest 39 passés** · `tsc --noEmit` OK · `vite build` OK · **Playwright 28 passés / 2 ignorés** (Chromium bureau + Pixel 7 mobile ; ignorés = cas conditionnels par projet).

## Non exécuté dans cet environnement
- **Docker / Compose** : Tesseract ajouté aux images, **non construites** (Docker indisponible ici).
- **Microsoft Word / Excel réels** : jamais utilisés ; la fidélité est vérifiée par inspection du XML, par openpyxl/xlrd/xlwt et par LibreOffice (oracle indépendant).

## Limites connues
Voir README (« Limites connues »). Principales : fidélité PDF→DOCX par flux (pas de mise en page libre au point près), tableaux sans bordures ni alignement non détectés, OCR dépendant de la qualité du scan (sans redressement automatique), XLS → autres : valeurs calculées seulement, Compresser indisponible pour DOCX/TXT/tableurs/ZIP.

## Prochaines actions suggérées
1. `docker compose up --build` ; passage manuel (3 langues, 2 thèmes, mobile).
2. Essayer avec **vos vrais PDF** (le moteur est validé sur des documents de référence construits ; les PDF réels sont plus variés) et nous remonter les cas qui s'écartent.
3. Authentification + limitation de débit avant toute exposition publique.
