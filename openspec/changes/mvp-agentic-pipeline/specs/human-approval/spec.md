# Spec Delta — Human Approval (MVP-2)

## ADDED Requirements

### Requirement: Demandes et décisions persistées, auditables et immuables

Le bounded context `human_approval` SHALL persister durablement les demandes `SPEC`/`PLAN`/`PR` et les décisions humaines `APPROVED`/`REJECTED` dans PostgreSQL (`approval`), avec identité opérateur, historique append-only, idempotence et immutabilité.

#### Scenario: Création idempotente d'une demande
- **WHEN** l'orchestrateur demande la création d'une demande avec une clé d'idempotence et les références workflow/étape/porte/artefact exactes
- **THEN** la demande `PENDING` est persistée avec un historique `approval.requested` et un événement outbox `ApprovalRequested` ; un rejeu de la même commande retourne la même demande sans doublon et une clé réutilisée avec un autre contenu est refusée.

#### Scenario: Décision unique, attribuée et auditable
- **WHEN** un opérateur autorisé décide une demande `PENDING` avec `APPROVED` ou `REJECTED`, un commentaire facultatif et une clé d'idempotence
- **THEN** la décision est persistée avec l'identité et les rôles de l'opérateur, le statut de la demande change, et historique + événement `ApprovalGranted`/`ApprovalRejected` sont écrits dans la même transaction ; un rejeu idempotent ne crée ni second décision ni second événement.

#### Scenario: Décision concurrente ou déjà décidée
- **WHEN** deux décisions concurrentes ou successives ciblent la même demande
- **THEN** une seule décision gagne et la seconde est refusée sans modifier la demande, la décision ou l'outbox.

#### Scenario: Immutabilité au stockage
- **WHEN** une tentative de modification ou de suppression directe d'une décision ou d'un historique d'audit est effectuée
- **THEN** PostgreSQL la refuse par trigger.

#### Scenario: Statuts bornés au besoin MVP-2
- **WHEN** une demande est créée puis décidée
- **THEN** seuls `PENDING`, `APPROVED` et `REJECTED` sont utilisés ; l'expiration et la révocation sont différées hors de cet incrément.

### Requirement: Identité locale, rôles et autorisations fail-closed

L'identité opérateur SHALL provenir d'une configuration locale déclarant rôles et permissions ; toute identité inconnue, non autorisée, agent, `SYSTEM` ou `simulated-approver` MUST être refusée fail-closed.

#### Scenario: Opérateur non autorisé
- **WHEN** un opérateur sans rôle `maintainer`/`operator`, sans permission `approval.read`/`approval.decide` ou sans permission pour la porte ciblée tente de lire ou décider
- **THEN** l'opération est refusée sans effet de bord.

#### Scenario: Identité inconnue ou réservée
- **WHEN** l'identité demandée est absente de la configuration, correspond à un agent, à `SYSTEM`, à `simulated-approver` ou que la configuration est invalide
- **THEN** la lecture/décision est refusée fail-closed.

#### Scenario: Limite d'authentification documentée
- **WHEN** le mécanisme d'identité locale est utilisé
- **THEN** il est documenté comme autorisation locale sans authentification forte (pas d'OIDC/OAuth/GitHub OAuth) ; la protection du fichier local est la racine de confiance de développement/test.

### Requirement: Artefact obsolète refusé avant décision

Avant toute décision sur une porte `SPEC`/`PLAN`, `human_approval` SHALL vérifier via un port publié que la version exacte est courante, `VALIDATED`, fraîche et de hash/schema conformes.

#### Scenario: Artefact devenu obsolète
- **WHEN** une nouvelle version de l'artefact a été proposée/validée après la création de la demande
- **THEN** toute décision sur l'ancienne version est refusée (`StaleArtifactError`), la demande reste `PENDING` et aucun événement de décision n'est émis.

#### Scenario: Porte PR sans artefact
- **WHEN** la demande cible la porte `PR`
- **THEN** aucune vérification d'artefact n'est appliquée et la décision porte sur le workflow et l'étape concernés.

### Requirement: Intégration workflow par port et événements, sans couplage

L'orchestrateur `workflow` SHALL rester propriétaire de son état et créer les demandes via un port idempotent ; les décisions MUST être propagées par outbox/inbox, pont SDD M2 et reprise durable sans import direct de `human_approval`.

#### Scenario: Porte SPEC/PLAN approuvée
- **WHEN** un opérateur autorisé approuve une demande `SPEC` ou `PLAN`
- **THEN** la décision persistée est relayée ; le pont SDD applique `ApplyApprovalDecision` à M2 avec acteur `SYSTEM`, M2 émet `ArtifactApproved`, et le workflow reprend vers l'état suivant avec l'identité de l'opérateur dans la liaison d'approbation.

#### Scenario: Rejet d'une porte
- **WHEN** un opérateur autorisé rejette une demande `SPEC`, `PLAN` ou `PR` avec un commentaire
- **THEN** le workflow revient à l'état de correction correspondant (`SPECIFYING`, `PLANNING` ou `IMPLEMENTING`), le commentaire est transmis comme feedback et une nouvelle demande est créée pour la révision corrigée.

#### Scenario: Porte PR configurable
- **WHEN** la porte PR est désactivée par configuration
- **THEN** aucune demande PR n'est créée et le workflow passe directement à `CREATING_PR`.

#### Scenario: Reprise après interruption et événements dupliqués
- **WHEN** la décision est commitée mais le processus s'arrête avant la reprise du workflow, ou qu'un événement est relivré
- **THEN** un redémarrage reprend le traitement depuis la base durable une seule fois, sans perdre la décision ni dupliquer transition ou décision.

#### Scenario: Contournement par agent ou SYSTEM impossible
- **WHEN** un agent ou `SYSTEM` tente de décider une demande `PENDING` ou de contourner une porte
- **THEN** la tentative est refusée ; `SYSTEM` ne peut que consommer une décision déjà enregistrée par un opérateur humain autorisé et aucune transition n'est appliquée sans décision persistée.

### Requirement: CLI opérateur minimale et observabilité

Une CLI minimale SHALL permettre à un opérateur configuré de lister, consulter, approuver/rejeter avec commentaire et consulter l'historique via les seuls services applicatifs `human_approval`, avec sortie JSON et sans API/UI publique.

#### Scenario: Parcours CLI complet
- **WHEN** un opérateur configuré utilise `pending`, `show`, `artifact`, `approve`/`reject` et `history`
- **THEN** chaque commande passe par le service applicatif, respecte l'identité/rôles configurés et produit une sortie JSON cohérente avec la persistance.

#### Scenario: Configuration ou identité absente
- **WHEN** la configuration requise manque ou l'identité sélectionnée n'est pas autorisée
- **THEN** la CLI échoue avec un code non nul et un message JSON sur stderr sans modifier les données.
