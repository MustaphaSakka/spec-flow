# ADR-0024 — Extension additive M2 : commande explicite d'expiration d'une liaison d'approbation

- **Statut** : Accepté (M3 — exception autorisée à la contrainte de non-modification fonctionnelle de M2)
- **Date** : 2026-12-17

## Contexte

La revue architecturale M3 a identifié une incohérence sémantique : le pont SDD prévu pour traiter `ApprovalExpired` après approbation appelait `RevokeApproval`, ce qui fait passer la `ApprovalBinding` M2 au statut `REVOKED` et émet `ApprovalBindingInvalidated(status=REVOKED)`. Or une expiration n'est pas une révocation ; le domaine M2 possède déjà `ApprovalBindingStatus.EXPIRED` et supporte l'invalidation par expiration pour une décision reçue après échéance, mais n'expose aucune commande applicative permettant de passer une liaison déjà `VALID` à `EXPIRED` lorsqu'une approbation valide expire dans le temps.

La contrainte initiale M3 interdit les modifications fonctionnelles de M2. L'extension décrite ici est une **exception explicitement autorisée** à cette contrainte : elle reste strictement additive, sans modifier les commandes, schémas, payloads ou responsabilités existants.

## Décision

Ajouter à M2 une **commande applicative additive** `ExpireApprovalBinding` (nom cible : `ExpireApprovalBindingCommand`) :

- **Acteur** : `SYSTEM` uniquement (appelée par le pont d'intégration M3) ; jamais un agent ni un humain non système.
- **Entrée** : `(artifact_id, artifact_version_id, content_hash, schema_version, approval_ref, expired_at, reason)` avec vérification de correspondance de la cible et de la liaison courante.
- **Effet** : si la liaison courante est `VALID`, elle passe à `EXPIRED` via le mécanisme d'invalidation existant du domaine M2 (statut `EXPIRED`, `invalidated_at`, `reason`), l'historique des liaisons est conservé, l'artefact reste `APPROVED` mais `approval_valid_at` et `is_usable_at` deviennent faux ; émission d'un événement `ApprovalBindingInvalidated` avec `status="EXPIRED"` et `approval_ref` dans la même transaction.
- **Conservation stricte `EXPIRED` / `REVOKED`** : `ExpireApprovalBinding` ne produit jamais `REVOKED` ; `RevokeApproval` reste réservée aux révocations humaines et produit `REVOKED`. `ApplyApprovalDecision` reste réservée aux décisions d'approbation/rejet. L'expiration avant décision ne crée aucune liaison M2 et n'appelle aucune commande M2.
- **Idempotence** : un second appel sur une liaison déjà `EXPIRED` retourne le résultat existant sans nouvel événement ; sur une liaison `REVOKED` ou `INVALIDATED`, rejet explicite sans changement.
- **Aucune modification** des commandes existantes (`RequestArtifactApproval`, `ApplyApprovalDecision`, `RevokeApproval`), de leurs signatures, de leurs effets, des schémas, des payloads ni des responsabilités des contextes. M2 reste propriétaire du cycle de vie de l'artefact et de la liaison ; Human Approval reste propriétaire de la décision et de l'expiration.
- **Périmètre de l'exception** : toute autre modification fonctionnelle de M2 reste interdite ; seule cette commande additive est autorisée.

## Critères d'acceptation

1. `ExpireApprovalBinding` est exposée par le service applicatif M2 et accepte uniquement un acteur `SYSTEM`.
2. Sur une liaison `VALID` avec cible exacte (artefact, version, hash, `schema_version`, `approval_ref`), le statut devient `EXPIRED`, `invalidated_at` et `reason` sont renseignés, l'historique des liaisons est conservé, l'artefact reste `APPROVED`, `approval_valid_at`/`is_usable_at` retournent faux, et exactement un `ApprovalBindingInvalidated` avec `status="EXPIRED"` est écrit dans l'outbox dans la même transaction.
3. Le rejeu avec la même clé d'idempotence ne crée pas de second événement et retourne le résultat existant.
4. Une cible inexistante ou un hash/`schema_version`/`approval_ref` non concordant est rejeté sans changement ni événement.
5. Une liaison déjà `REVOKED` ou `INVALIDATED` est rejetée sans changement ni événement ; une liaison déjà `EXPIRED` est traitée de façon idempotente.
6. Un acteur non `SYSTEM` (agent, humain ou rôle non autorisé) est refusé et audité.
7. `RevokeApproval` continue de produire `REVOKED` ; `ApplyApprovalDecision` conserve ses comportements `APPROVED`/`REJECTED`/expiration de décision ; aucune signature ni schéma d'entrée/sortie de ces commandes n'a changé.
8. Le pont M3 appelle `ExpireApprovalBinding` pour `ApprovalExpired` post-approbation, `RevokeApproval` pour `ApprovalRevoked`, `ApplyApprovalDecision` pour `ApprovalGranted`/`ApprovalRejected`, et n'appelle aucune commande M2 pour `ApprovalExpired` avant décision ; le résultat M2 est `EXPIRED` (jamais `REVOKED`) pour une expiration.

## Tests de non-régression

- **Suite M2 existante inchangée et verte** : domaine (`ApprovalBinding`, `Artifact`, `ValidationReport`, etc.), contrats, adaptation M2, tests d'intégration PostgreSQL et tests d'architecture/import-linter.
- **Contrats existants** : tests de non-régression sur `RequestArtifactApproval`, `ApplyApprovalDecision` (approuvé, rejeté, décision expirée, hash incohérent, acteur non système), `RevokeApproval` (statut `REVOKED`, historique, événement `ApprovalBindingInvalidated(REVOKED)`), `GetArtifact`, `GetApprovalStatus` ; aucune modification des schémas de commandes/résultats ni des payloads d'événements existants.
- **Cycle de vie de l'artefact** : après `ExpireApprovalBinding`, la version reste `APPROVED`, `approval_valid=false`, `usable=false`, une nouvelle version/approbation reste possible ; `SUPERSEDED`/fraîcheur inchangés ; aucun `ArtifactApproved`/`ArtifactSuperseded` supplémentaire n'est émis.
- **Événements** : `ApprovalBindingInvalidated(status=EXPIRED)` est sérialisé avec le même `schema_version` que l'événement existant, sans nouveau type ni nouvelle version ; les consommateurs existants qui inspectent `status` distinguent `EXPIRED` de `REVOKED`.
- **Idempotence et concurrence** : rejeu séquentiel et concurrence de `ExpireApprovalBinding` avec `RevokeApproval`/`ApplyApprovalDecision` sur la même version → un seul état cohérent, pas de double événement, conflits explicites.
- **Migrations / intégrité** : aucune migration de schéma requise (le statut `EXPIRED` existe déjà dans `approval_bindings.status`) ; tests d'intégration PostgreSQL démontrant atomicité liaison + événement + audit et rollback en cas d'échec.
- **Frontières** : aucun import direct entre `specification` et `human_approval`/`workflow` ; tests d'architecture existants maintenus ; M1 non touché.

## Alternatives considérées

1. **Appeler `RevokeApproval` avec motif `approval_expired`** : aucune modification M2, mais produit un statut/événement `REVOKED` faux et brouille audit et gouvernance. Rejeté.
2. **Appeler `ApplyApprovalDecision` avec une décision passée et une échéance dépassée** : détourne la sémantique d'une décision, exige un `approver_id` et un `approval_ref` non consommé, et complique l'idempotence/historique. Rejeté.
3. **Laisser la liaison `VALID` et s'appuyer sur la validité dérivée + événements Human Approval** : aucune modification M2, mais le statut stocké contredit le modèle M2 et aucun `ApprovalBindingInvalidated` n'est émis ; les consommateurs qui n'écoutent que M2 ne voient pas l'expiration. Rejeté.
4. **Écrire directement dans les tables M2 depuis le pont** : viole les frontières de modules et l'hexagonal. Rejeté.

## Conséquences

**Positives** : sémantique `EXPIRED` exacte, audit cohérent, M2 conforme à son modèle de liaison, aucune régression des commandes existantes, responsabilités inchangées, exception strictement circonscrite.

**Négatives / risques** : ajout d'une petite surface applicative et de tests dans M2 ; M3.2 en dépend explicitement et ne peut démarrer tant que cette commande et ses tests de non-régression ne sont pas livrés ; discipline requise pour que l'exception ne serve pas de précédent à d'autres modifications M2.

## Références

- [`docs/architecture/human-approval.md`](../architecture/human-approval.md)
- [`docs/architecture/sdd-engine.md`](../architecture/sdd-engine.md)
- [`ADR-0022`](0022-human-approval-bounded-context.md)
- [`openspec/changes/m3-workflow-orchestration-human-approval/design.md`](../../openspec/changes/m3-workflow-orchestration-human-approval/design.md)
- [`openspec/changes/m3-workflow-orchestration-human-approval/specs/specification-management/spec.md`](../../openspec/changes/m3-workflow-orchestration-human-approval/specs/specification-management/spec.md)
