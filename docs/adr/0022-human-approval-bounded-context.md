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
- **Intégration SDD sans couplage** : adaptateur d'infrastructure implémentant `ApprovalGateway` (appelle les services applicatifs Human Approval) ; pont événementiel idempotent consommant les décisions/expirations/révocations ciblant `ARTIFACT` et invoquant les commandes M2 existantes (`ApplyApprovalDecision`, `RevokeApproval`) avec acteur `SYSTEM` et résolution de `artifact_version_id` via `GetArtifact`. Les contrats M2 restent inchangés.
- **Intégration Workflow** : les gates de workflow passent par des cibles `WORKFLOW_GATE` ; l'approbation d'un artefact reste un événement SDD consommé par le workflow ; Human Approval ne modifie jamais l'état d'un workflow ni d'un artefact.
- Limitation documentée : M2 n'offrant pas de commande d'expiration post-approbation, le pont propage `ApprovalExpired` après approbation via `RevokeApproval` (statut M2 `REVOKED`, motif `approval_expired`).

## Alternatives considérées

1. **Intégrer les approbations dans le SDD Engine** : duplique l'authentification, la révocation et l'expiration ; viole la séparation des responsabilités ; rejeté.
2. **Intégrer les approbations dans l'Orchestrateur** : confond gate de workflow et approbation d'artefact ; rejeté.
3. **Modifier le contrat `ApprovalGateway` M2** : interdit sans nécessité ; l'adaptateur et le pont suffisent, avec une limitation connue pour l'expiration post-approbation.
4. **Dépendance directe des domaines SDD/Workflow ↔ Human Approval** : couplage fort et tests croisés ; rejeté au profit des ports et événements.
5. **Stocker l'identité/mots de passe dans Human Approval** : risque de sécurité ; rejeté au profit d'un port d'identité externe.

## Conséquences

**Positives** : séparation nette des trois états, décisions historisées/auditables, politiques et identité remplaçables, aucune modification M2, intégration testable par ports/fakes.

**Négatives / risques** : adaptation en deux sens (gateway + pont) à maintenir et tester contre les boucles ; expiration post-approbation approximée en `REVOKED` côté M2 ; dépendance à OQ-04/OQ-05 pour la production ; pas d'UI/API en M3.

## Références

- [`docs/architecture/human-approval.md`](../architecture/human-approval.md)
- [`docs/architecture/sdd-engine.md`](../architecture/sdd-engine.md)
- [`ADR-0006`](0006-approbations-humaines-conditionnelles.md), [`ADR-0019`](0019-contrats-agents-frontieres-sdd.md)
