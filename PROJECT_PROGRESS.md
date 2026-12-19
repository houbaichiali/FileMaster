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

## Phase gestion des fichiers texte et gros fichiers (`feature/text-management-large-files`)
| Livraison | Détails |
|---|---|
| Formats texte reconnus à l'upload | TXT (UTF-8, BOM, UTF-16, ANSI cp1252 — fichiers du Bloc-notes), MD (+ .markdown/.log/.text), HTML (+ .htm), XML, JSON (+ JSON Lines), RTF, ODT, DOC (validation au contenu ; JSON/XML mal formés rejetés) |
| Fusion multi-formats | TXT/MD/HTML/XML/JSON/RTF/ODT/DOC/DOCX/CSV/TSV + PDF → **un seul** fichier TXT, DOCX ou PDF ; ordre au choix, séparateurs (aucun/ligne vide/saut de page/texte personnalisé) ; titres, listes, tableaux, images et liens conservés (DOC/RTF/ODT via LibreOffice si présent, lecteurs internes documentés sinon) ; **plan avant traitement** (`/api/organize/inspect-text`) listant ce qui sera abandonné + avertissements dans le résultat |
| Découpage | lignes, caractères, mots, paragraphes, taille maximale (coupure alignée sur les lignes), plages personnalisées, titres (MD), sections HTML autonomes, éléments XML (racine et espaces de noms conservés), tableau JSON → fragments valides, JSONL par enregistrements, DOCX/ODT/DOC/RTF aux titres ou par plages de paragraphes ; ZIP final avec dossier dédié ; coupure brute uniquement sur option explicite, avec avertissement |
| Conversions ajoutées | MD/HTML/RTF/ODT/DOC/XML/JSON → PDF/DOCX/TXT selon les combinaisons réellement implémentées |
| Compression des fichiers texte | empaquetage **ZIP en flux** (blocs de 1 Mio, ZIP64, mémoire constante) — testé à 32 Mio et **1 Gio** |
| Gros fichiers | aucun plafond applicatif (`/api/formats` → `max_upload_mb: null`) ; sessions reprises testées (interruption → reprise à l'octet exact) ; session **20 Go déclarés acceptée** (disque simulé) et refusée avec erreur 507 honnête sur le disque réel ~8 Go ; épuisement disque en cours d'upload → 507 ; aller-retour **1 Gio** complet (upload par blocs 8 Mio → compression ZIP en flux → découpage en 4-5 parties) ; fusion en flux de 2 × 200 Mio |
| Interface | page Organiser : détection automatique des opérations par famille, réordonnancement des fichiers, panneau fusion (format, séparateurs) avec dialogue de plan, panneau découpage avec méthodes par format ; page Compresser : mode ZIP pour les documents texte ; i18n EN/FR/AR complète (test de parité) |

État après cette phase (mêmes critères) : **backend 198 passés / 5 ignorés / 0 échoués** (+46 : `test_textdoc.py` 39, `test_large_files.py` 7) · **Vitest 42 passés** · `tsc --noEmit` OK · `vite build` OK · **Playwright 34 passés / 2 ignorés** (bureau + mobile).

## Non exécuté dans cet environnement
- **Docker / Compose** : Tesseract ajouté aux images, **non construites** (Docker indisponible ici).
- **Microsoft Word / Excel réels** : jamais utilisés ; la fidélité est vérifiée par inspection du XML, par openpyxl/xlrd/xlwt et par LibreOffice (oracle indépendant).

## Limites connues
Voir README (« Limites connues »). Principales : fidélité PDF→DOCX par flux (pas de mise en page libre au point près), tableaux sans bordures ni alignement non détectés, OCR dépendant de la qualité du scan (sans redressement automatique), XLS → autres : valeurs calculées seulement, fusion texte : images perdues en sortie TXT et DOC/RTF/ODT simplifiés sans LibreOffice, compression des documents texte = empaquetage ZIP (pas de recompression image/vidéo).

## Prochaines actions suggérées
1. `docker compose up --build` ; passage manuel (3 langues, 2 thèmes, mobile).
2. Essayer avec **vos vrais PDF** (le moteur est validé sur des documents de référence construits ; les PDF réels sont plus variés) et nous remonter les cas qui s'écartent.
3. Authentification + limitation de débit avant toute exposition publique.
