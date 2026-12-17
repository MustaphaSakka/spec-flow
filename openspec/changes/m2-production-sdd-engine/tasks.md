# Tasks — M2 : Production SDD Engine

> Tâches prévues pour l'implémentation **après validation du cadrage M2**. Aucune n'est exécutée en M2.

## 1. Socle canonique et schémas

- [x] 1.1 Définir la spécification `SPEC-CANON-JSON v1` (normalisation NFC, tri des clés, entiers, rejet doublons/NaN/flottants, bornes) et implémenter le canonicaliseur pur dans le domaine ; vérifier par tests de propriétés et vecteurs de référence
- [x] 1.2 Implémenter le calcul et la vérification `sha256:<hex>` du contenu canonique avec domaine de séparation type/schemaVersion ; vérifier que toute altération change le hash et qu'un hash divergent est rejeté
- [x] 1.3 Versionner les schémas JSON Schema 2020-12 des sept types (`PRD`, `FUNCTIONAL_SPECIFICATION`, `TECHNICAL_SPECIFICATION`, `ARCHITECTURE_DOCUMENT`, `IMPLEMENTATION_PLAN`, `TASK`, `VALIDATION_REPORT`) dans `docs/specifications/sdd-artifacts.md` et le registre de schémas ; vérifier la validation de contenus valides/invalides
- [x] 1.4 Créer les modèles Pydantic v2 des contrats de commandes/requêtes et les tests de parité avec les JSON Schema ; vérifier qu'une divergence échoue
- [x] 1.5 Définir les profils d'artefacts versionnés et la validation de conformité au profil (types requis/optionnels) ; vérifier qu'un profil sans type optionnel est accepté

## 2. Domaine artefacts, cycle de vie et approbations

- [x] 2.1 Implémenter les value objects (`ArtifactId`, `ArtifactVersionId`, `ArtifactRef`, `SchemaVersion`, `ContentHash`, `Provenance`, `ScopeId`, `ValidationOutcome`, `TraceNodeRef`, `ExternalRef`) ; vérifier bornes et invariants par tests unitaires
- [x] 2.2 Implémenter l'agrégat `Artifact` et l'entité `ArtifactVersion` (identité stable, numérotation, réutilisation de contenu identique, `supersedes`, immuabilité) ; vérifier par tests de création/révision/déduplication
- [x] 2.3 Implémenter la machine de cycle de vie `DRAFT → VALIDATED → APPROVED → SUPERSEDED`, les modes d'approbation `HUMAN`/`POLICY_AUTO`/`NOT_APPLICABLE` et le rejet des transitions interdites ; vérifier chaque transition et chaque refus
- [x] 2.4 Implémenter `ApprovalBinding` (référence décision, hash/schema exacts, expiration, révocation, invalidation) et les règles de réapprobation ; vérifier qu'une approbation d'un ancien hash est refusée
- [x] 2.5 Implémenter la fraîcheur (`FRESH`/`STALE`) et la propagation d'obsolescence aux dépendants lors de `APPROVED → SUPERSEDED` (sans réécriture du contenu) ; vérifier propagation, impact et rafraîchissement
- [x] 2.6 Implémenter `ValidationReport` immuable et les règles d'idempotence/déduplication des validations ; vérifier qu'une tentative de modification est refusée

## 3. Validation déterministe et analyse sémantique consultative

- [x] 3.1 Implémenter la validation structurelle (JSON Schema, bornes, Markdown restreint sans HTML/script, identifiants uniques, références internes) ; vérifier validité échec et absence d'appel externe
- [x] 3.2 Implémenter la validation de dépendances et de profil (scope, types/versions, amont approuvé/frais, cycles, types requis) ; vérifier dépendance manquante, amont non approuvé et cycle
- [x] 3.3 Implémenter le moteur de règles métier versionné (`ValidationRuleSet` immuable, résultat reproductible, références de versions) ; vérifier règle violée, reproductibilité et changement de version de règles
- [x] 3.4 Définir le port `SemanticAnalysisPort` et son mode consultatif (constats non bloquants par eux-mêmes, provenance modèle/prompt/hash, `NEEDS_REVIEW` si politique) ; vérifier qu'un constat LLM ne peut jamais valider seul
- [x] 3.5 Implémenter l'agrégation des résultats en `PASSED`/`FAILED`/`NEEDS_REVIEW` et la génération du `ValidationReport` lié au hash exact ; vérifier qu'une analyse indisponible respecte la politique

## 4. Traçabilité, couverture et références externes

- [x] 4.1 Implémenter l'extraction déterministe des éléments traçables (`Requirement`, `AcceptanceCriterion`, `ArchitectureDecision`) et la validation des identifiants stables/dupliqués ; vérifier par fixtures
- [x] 4.2 Implémenter `ExternalReference` (`CODE_CHANGE`, `TEST`, `EVIDENCE`) et les liens typés (`SPECIFIES`, `IMPLEMENTS`, `ADDRESSES`, `DECOMPOSED_INTO`, `IMPLEMENTED_BY`, `VERIFIED_BY`, `EVIDENCED_BY`, `SUPERSEDES`, `DERIVES_FROM`) avec contrôle de scope ; vérifier doublon idempotent et lien inter-scope refusé
- [x] 4.3 Implémenter `TraceLink` append-only, rétractation motivée auditée et détection des cycles ; vérifier qu'aucune suppression physique n'est possible
- [x] 4.4 Implémenter la matrice de couverture et la détection des écarts (exigence non couverte, tâche sans exigence, exemption `chore` justifiée) ; vérifier les rapports déterministes
- [x] 4.5 Implémenter les requêtes de traçabilité (`GetTraceabilityMatrix`, `ListUncoveredRequirements`, `ListStaleArtifacts`, `GetObsolescenceImpact`) ; vérifier les résultats sur un graphe de référence

## 5. Contrats d'utilisation par les agents et frontières

- [x] 5.1 Définir et implémenter les services applicatifs entrants (`CreateArtifact`, `ProposeArtifactVersion`, `SubmitForValidation`, `RequestArtifactApproval`, `RecordExternalReference`, `AddTraceLink`, `RetractTraceLink`, queries) avec DTO Pydantic et provenance obligatoire
- [x] 5.2 Implémenter la matrice de permissions producteurs par type/rôle d'agent et l'interdiction d'approbation/validation/promotion par un agent ; vérifier tous les refus
- [x] 5.3 Implémenter l'intégration sortante vers `Human Approval` (port de demande + consommation idempotente des décisions/expirations/révocations) et l'interdiction de modifier `WorkflowRun` ; vérifier liaison par hash et séparation workflow
- [x] 5.4 Implémenter l'idempotence des commandes (clé unique, résultat rejoué, payload identique) et la concurrence optimiste (`expectedVersion`, conflits) ; vérifier doublons et courses
- [x] 5.5 Définir les contrats d'événements versionnés (`ArtifactVersionCreated`, `ValidationCompleted`, `ArtifactValidated`, `ArtifactApproved`, `ArtifactSuperseded`, `ArtifactBecameStale`, `ApprovalBindingInvalidated`, `ExternalReferenceLinked`) ; vérifier sérialisation et stabilité

## 6. Persistance PostgreSQL, stockage de contenus et outbox

- [x] 6.1 Créer la migration Alembic du schéma `specification` (scopes, définitions, profils, jeux de règles, artefacts/versions, approbations, rapports/constats, références externes, liens, éléments, commandes, événements, outbox) avec contraintes uniques et index ; vérifier `upgrade`/`downgrade`/`upgrade` sur PostgreSQL vierge
- [x] 6.2 Implémenter les tables SQLAlchemy 2.0 Core, repositories et l'`UnitOfWork` transactionnelle ; vérifier atomicité artefact + version + validation + outbox et rollback complet
- [x] 6.3 Implémenter `ContentStorePort` (adaptateur système de fichiers/objet en test) adressé par hash, écriture idempotente, vérification à la lecture et GC des orphelins ; vérifier contenu corrompu et échec DB
- [x] 6.4 Implémenter les contraintes d'unicité (`version_number`, `content_hash`, liens, références, idempotence) et les conflits `ON CONFLICT` ; vérifier les doublons séquentiels et concurrents
- [x] 6.5 Implémenter l'audit append-only via `AuditSink`/outbox et les tests d'intégrité ; vérifier la reconstruction et la détection d'altération

## 7. Sécurité, frontières architecturales, documentation et contrôles

- [x] 7.1 Écrire les fixtures hostiles (injection de prompt dans les champs, HTML/script, tailles/déprofondeurs excessives, chemins hostiles, liens inter-scopes) et vérifier le refus ou le traitement comme données
- [x] 7.2 Écrire les tests de non-régression/golden pour artefacts générés par LLM (valides, invalides, ambigus) et vérifier que la conformité ne dépend jamais seule du LLM
- [x] 7.3 Écrire les tests d'architecture (import-linter + AST) : domaine pur sans FastAPI/Pydantic/SQLAlchemy/OpenSpec/LLM ; application sans adaptateurs ; adaptateurs sans bootstrap
- [x] 7.4 Vérifier par tests d'intégration PostgreSQL : concurrence de deux révisions, atomicité des transitions et propagation d'obsolescence, idempotence des commandes, outbox
- [x] 7.5 Mettre à jour la documentation si des écarts apparaissent (sdd-artifacts, sdd-engine, ADR, open-questions, roadmap) et vérifier les liens
- [x] 7.6 Exécuter `pytest`, `ruff check`, `mypy` strict, `lint-imports` et `openspec validate m2-production-sdd-engine --strict` ; consigner les résultats

## Workflow follow-up

- Revue humaine du cadrage M2 et arbitrage des questions ouvertes OQ-17 à OQ-20 ainsi que des prérequis OQ-03/OQ-04/OQ-05/OQ-06.
- Après implémentation et revue : archiver le changement et vérifier la mise à jour de `openspec/specs/specification-management/spec.md`.
