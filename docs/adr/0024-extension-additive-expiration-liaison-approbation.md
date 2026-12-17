# ADR-0024 — Extension additive M2 : commande explicite d'expiration d'une liaison d'approbation

- **Statut** : Proposé (revue M3 — nécessite validation explicite car extension additive de M2)
- **Date** : 2026-12-17

## Contexte

La revue architecturale M3 a identifié une incohérence sémantique : le pont SDD prévu pour traiter `ApprovalExpired` après approbation appelait `RevokeApproval`, ce qui fait passer la `ApprovalBinding` M2 au statut `REVOKED` et émet `ApprovalBindingInvalidated(status=REVOKED)`. Or une expiration n'est pas une révocation ; le domaine M2 possède déjà `ApprovalBindingStatus.EXPIRED` et supporte l'invalidation par expiration pour une décision reçue après échéance, mais n'expose aucune commande applicative permettant de passer une liaison déjà `VALID` à `EXPIRED` lorsqu'une approbation valide expire dans le temps. Sans cette commande, le pont M3 ne peut préserver la sémantique métier sans écrire directement dans le domaine ou la base M2.

## Décision proposée

Ajouter à M2 une **commande applicative additive** `ExpireApprovalBinding` (nom cible : `ExpireApprovalBindingCommand`) :

- Acteur `SYSTEM` uniquement (appelée par le pont d'intégration M3) ; jamais un agent.
- Cible : `(artifact_id, artifact_version_id, content_hash, schema_version, approval_ref, expired_at, reason)` avec vérification de correspondance de la cible et de la liaison courante.
- Effet : si la liaison courante est `VALID`, elle passe à `EXPIRED` via le mécanisme d'invalidation existant du domaine M2 (statut `EXPIRED`, `invalidated_at`, `reason`), l'historique est conservé, l'artefact reste `APPROVED` mais `approval_valid_at` devient faux ; émission d'un événement `ApprovalBindingInvalidated` avec statut `EXPIRED` et `approval_ref` dans la même transaction.
- Idempotente : un second appel sur une liaison déjà `EXPIRED` retourne le résultat existant sans nouvel événement ; sur une liaison `REVOKED`/`INVALIDATED`, rejet explicite sans changement.
- **Aucune modification** des commandes existantes (`RequestArtifactApproval`, `ApplyApprovalDecision`, `RevokeApproval`), des schémas, des payloads ni des responsabilités des contextes. M2 reste propriétaire du cycle de vie de l'artefact et de la liaison ; Human Approval reste propriétaire de la décision et de l'expiration.
- `RevokeApproval` reste réservée aux révocations humaines ; `ApplyApprovalDecision` reste réservée aux décisions d'approbation/rejet ; l'expiration avant décision ne crée aucune liaison M2 (aucun appel).

Cette extension est **additive mais modifie la surface applicative de M2** : elle contredit la lettre de la contrainte M3 « pas de modification fonctionnelle de M2 » et doit donc être explicitement validée (ou rejetée) dans le cadre de la revue M3. Si elle est rejetée, la solution de repli est de ne pas appeler `RevokeApproval` pour l'expiration (M2 conserve une liaison `VALID` à échéance dépassée, invalidité dérivée par `is_valid_at`) et de faire consommer `ApprovalExpired` directement par l'orchestrateur ; cette repli laisse un écart avec le modèle M2 qui prévoit le statut `EXPIRED` et l'événement d'invalidation.

## Alternatives considérées

1. **Appeler `RevokeApproval` avec motif `approval_expired`** : réutilise une commande existante sans toucher M2, mais produit un statut/événement `REVOKED` faux et brouille audit et gouvernance. Rejeté.
2. **Appeler `ApplyApprovalDecision` avec une décision passée et une échéance dépassée** : détourne la sémantique d'une décision, exige un `approver_id` et un `approval_ref` non consommé, et complique l'idempotence/historique. Rejeté.
3. **Laisser la liaison `VALID` et s'appuyer sur la validité dérivée + événements Human Approval** : aucune modification M2, mais le statut stocké contredit le modèle M2 et aucun `ApprovalBindingInvalidated` n'est émis ; les consommateurs qui n'écoutent que M2 ne voient pas l'expiration. Repli possible mais moins propre.
4. **Écrire directement dans les tables M2 depuis le pont** : viole les frontières de modules et l'hexagonal. Rejeté.

## Conséquences

**Positives** : sémantique `EXPIRED` exacte, audit cohérent, M2 conforme à son modèle de liaison, aucune régression des commandes existantes, responsabilités inchangées.

**Négatives / risques** : nécessite une validation explicite d'une extension additive M2 et un petit ajout de code/tests M2 ; M3.2 en dépend ; si refusée, appliquer la solution de repli documentée (statut stocké `VALID` à échéance dépassée, événement Human Approval consommé directement par le workflow).

## Références

- [`docs/architecture/human-approval.md`](../architecture/human-approval.md)
- [`docs/architecture/sdd-engine.md`](../architecture/sdd-engine.md)
- [`ADR-0022`](0022-human-approval-bounded-context.md)
- [`openspec/changes/m3-workflow-orchestration-human-approval/design.md`](../../openspec/changes/m3-workflow-orchestration-human-approval/design.md)
