# ADR-0022 — Human Approval : bounded context autonome et intégration sans couplage

- **Statut** : Accepté (M3 cadrage)
- **Date** : 2026-12-17

## Contexte

M2 expose un port `ApprovalGateway` et un adaptateur en mémoire pour tests ; aucune demande d'approbation réelle, décision, expiration, révocation ou autorisation d'approbateur n'est implémentée. Le SDD Engine détient le statut des artefacts, le Workflow détient l'état des workflows. Il faut un contexte `human_approval` indépendant qui gère le cycle de vie des demandes sans confondre statut d'artefact, statut de demande et état de workflow, et sans modifier le contrat M2.

## Décision

- Créer le module hexagonal `human_approval` (schéma `approval`) propriétaire de `ApprovalRequest`, `ApprovalDecision` et de l'historique append-only.
- Cibles typées : `ARTIFACT` (`ArtifactRef` exact + hash + `schemaVersion` + scope) ou `WORKFLOW_GATE` (`workflowRunId`, clé de porte, hash du contexte) ; demande contextualisée avec demandeur, politique versionnée, échéance, corrélation, clé d'idempotence.
- Cycle `PENDING → APPROVED | REJECTED | EXPIRED | REVOKED` ; `APPROVED → EXPIRED | REVOKED` ; décisions uniques et conditionnelles au statut ; `four-eyes` et autorisations via un port de politique versionné ; identité via `IdentityProviderPort` (OQ-04/OQ-05 non tranchées, adaptateurs de configuration/test en M3), aucun secret stocké, fail-closed.
- Expiration idempotente planifiée (`ExpireDueApprovals`) et révocation humaine autorisée/motivée ; événements `ApprovalRequested`, `ApprovalGranted`, `ApprovalRejected`, `ApprovalExpired`, `ApprovalRevoked` dans l'outbox du module.
- **Intégration SDD sans couplage** : adaptateur d'infrastructure implémentant `ApprovalGateway` (appelle les services applicatifs Human Approval) ; pont événementiel idempotent consommant les décisions/expirations/révocations ciblant `ARTIFACT` et invoquant les commandes M2 (`ApplyApprovalDecision` pour décision, `RevokeApproval` pour révocation, et **`ExpireApprovalBinding`** pour expiration post-approbation — extension additive M2 proposée dans ADR-0024, soumise à validation explicite) avec acteur `SYSTEM` et résolution de `artifact_version_id` via `GetArtifact`. Les commandes et contrats M2 existants restent inchangés ; l'expiration avant décision n'appelle pas M2 (aucune liaison).
- **Intégration Workflow** : les gates de workflow passent par des cibles `WORKFLOW_GATE` ; l'approbation d'un artefact reste un événement SDD consommé par le workflow ; Human Approval ne modifie jamais l'état d'un workflow ni d'un artefact.
- Revue M3 : l'utilisation initiale de `RevokeApproval` pour `ApprovalExpired` produisait un statut `REVOKED` sémantiquement faux ; elle est remplacée par l'extension additive `ExpireApprovalBinding` (ADR-0024). Si cette extension est refusée, la solution de repli est documentée dans ADR-0024 (liaison `VALID` à échéance dépassée + consommation directe de `ApprovalExpired` par le workflow, sans faux `REVOKED`).

## Alternatives considérées

1. **Intégrer les approbations dans le SDD Engine** : duplique l'authentification, la révocation et l'expiration ; viole la séparation des responsabilités ; rejeté.
2. **Intégrer les approbations dans l'Orchestrateur** : confond gate de workflow et approbation d'artefact ; rejeté.
3. **Modifier le contrat `ApprovalGateway` M2** : interdit sans nécessité ; l'adaptateur et le pont suffisent, avec une limitation connue pour l'expiration post-approbation.
4. **Dépendance directe des domaines SDD/Workflow ↔ Human Approval** : couplage fort et tests croisés ; rejeté au profit des ports et événements.
5. **Stocker l'identité/mots de passe dans Human Approval** : risque de sécurité ; rejeté au profit d'un port d'identité externe.

## Conséquences

**Positives** : séparation nette des trois états, décisions historisées/auditables, politiques et identité remplaçables, intégration testable par ports/fakes, sémantique d'expiration exacte via l'extension additive ADR-0024.

**Négatives / risques** : adaptation en deux sens (gateway + pont) à maintenir et tester contre les boucles ; l'extension additive M2 `ExpireApprovalBinding` (ADR-0024) doit être explicitement validée et implémentée avant M3.2 ; dépendance à OQ-04/OQ-05 pour la production ; pas d'UI/API en M3.

## Références

- [`docs/architecture/human-approval.md`](../architecture/human-approval.md)
- [`docs/architecture/sdd-engine.md`](../architecture/sdd-engine.md)
- [`ADR-0006`](0006-approbations-humaines-conditionnelles.md), [`ADR-0019`](0019-contrats-agents-frontieres-sdd.md)
