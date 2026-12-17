# Spec Delta — Specification Management (extension additive M3)

## ADDED Requirements

### Requirement: Expiration explicite d'une liaison d'approbation (exception additive autorisée)
Le moteur SDD SHALL exposer une commande additive `ExpireApprovalBinding`, réservée à un acteur `SYSTEM`, qui fait passer une liaison `VALID` à `EXPIRED` pour la version et le hash exacts et émet `ApprovalBindingInvalidated` avec le statut `EXPIRED`, sans modifier les commandes, schémas ou payloads existants (exception additive autorisée par ADR-0024).

#### Scenario: Expiration d'une approbation valide
- **WHEN** le pont d'intégration invoque `ExpireApprovalBinding` pour une liaison `VALID` avec l'artefact, la version, le hash et la référence d'approbation exacts
- **THEN** la liaison passe à `EXPIRED` avec une date d'invalidation et un motif, l'historique est conservé, l'artefact reste `APPROVED` mais n'est plus utilisable et `ApprovalBindingInvalidated` est émis avec le statut `EXPIRED`

#### Scenario: Expiration idempotente
- **WHEN** la même commande d'expiration est rejouée avec la même clé d'idempotence
- **THEN** aucun second événement n'est émis et le résultat existant est retourné

#### Scenario: Cible ou état incompatible
- **WHEN** le hash ou la version ne correspond pas à la liaison ciblée, ou si la liaison est déjà `REVOKED` ou `INVALIDATED`
- **THEN** la commande est rejetée sans modifier la liaison ni émettre d'événement

#### Scenario: Acteur non autorisé
- **WHEN** un agent ou un acteur non système tente d'invoquer `ExpireApprovalBinding`
- **THEN** la commande est refusée et auditée

#### Scenario: Distinction avec la révocation
- **WHEN** une révocation est demandée sur une liaison `VALID` via la commande existante `RevokeApproval`
- **THEN** la liaison passe à `REVOKED` et l'événement émet le statut `REVOKED`, distinct du statut `EXPIRED` produit par `ExpireApprovalBinding`

#### Scenario: Commandes M2 existantes inchangées
- **WHEN** l'extension additive est déployée
- **THEN** les signatures, effets et schémas de `RequestArtifactApproval`, `ApplyApprovalDecision` et `RevokeApproval` restent inchangés et `RevokeApproval` reste réservée aux révocations
