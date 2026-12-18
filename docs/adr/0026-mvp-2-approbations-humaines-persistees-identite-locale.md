# ADR-0026 — MVP-2 : approbations humaines persistées minimales et identité locale

- **Statut** : Accepté (MVP-2)
- **Date** : 2026-12-18

## Contexte

MVP-1 a démontré le pipeline séquentiel avec des approbations simulées en mémoire (`SimulatedApprovalProcessor`, identité `simulated-approver`). MVP-2 doit remplacer ce mode pour les approbations réelles par des demandes et décisions persistées, auditées, liées à une identité d'opérateur, sans introduire OIDC/OAuth/GitHub OAuth (OQ-04) ni policies avancées non arbitrées (OQ-05). ADR-0022 décrit le bounded context `human_approval` complet (cycle incluant `EXPIRED`/`REVOKED`, `ExpireApprovalBinding` M2, fournisseur d'identité externe), livrable dans un M3.2 complet. Le mandat MVP-2 demande la priorité fiabilité/traçabilité/sécurité/simplicité, sans multiplier les statuts sans besoin démontré.

## Décision

- Créer le bounded context hexagonal `human_approval` (schéma PostgreSQL `approval`, migration réversible `0005_mvp_2_human_approval`) propriétaire de `ApprovalRequest`, `ApprovalDecision` immuable, de l'historique append-only, des commandes idempotentes et de l'outbox. Statuts MVP-2 retenus : `PENDING`, `APPROVED`, `REJECTED` ; une décision unique par demande (`UNIQUE(request_id)`), verrouillage de ligne pour les décisions concurrentes, triggers PostgreSQL refusant toute mutation/suppression des décisions et de l'historique.
- Identité locale configurée par fichier JSON (`operator_id`, `roles`, `permissions`), lue par un adaptateur `LocalIdentityProvider` fail-closed. Rôles autorisés pour agir : `maintainer` ou `operator` ; permissions `approval.read`, `approval.decide` (ou `approval.decide.<spec|plan|pr>`). `simulated-approver` est interdit au niveau domaine, configuration et contrainte PostgreSQL. Ce mécanisme est une **autorisation locale de développement/test**, pas une authentification forte : la CLI ne crée aucune identité et toute compromission du fichier local est hors du modèle de menace MVP-2.
- Intégration workflow par port explicite `ApprovalPort` (création idempotente de demande) : l'orchestrateur crée les demandes `SPEC`/`PLAN`/`PR` à l'entrée des états d'attente puis reste propriétaire de son état. `human_approval` ne dépend ni de `workflow` ni de `specification`. Les décisions sortent par l'outbox `approval` relayée par Event Delivery ; un pont de composition consomme `ApprovalGranted` ciblant un artefact et appelle la commande applicative M2 `ApplyApprovalDecision` (acteur `SYSTEM`, clé dérivée de l'événement) via l'adaptateur `ApprovalGateway` lisant la décision persistée ; les rejets et la porte PR reprennent le workflow par événements `ApprovalRejected`/`ApprovalGranted`.
- Avant toute décision sur un artefact, `human_approval` vérifie via `ArtifactStatusPort` (requête M2 publiée) que la version référencée est toujours courante, `VALIDATED`, fraîche et de hash/schema conformes ; sinon `StaleArtifactError` sans effet de bord.
- CLI minimale `specflow-approvals` (`pending`, `show`, `artifact`, `approve`, `reject`, `history`) passant uniquement par `HumanApprovalService`, sans API/UI publique ni accès direct aux tables.
- **Écart assumé par rapport au cadrage M3.2 complet** : `EXPIRED`/`REVOKED`, `ExpireDueApprovals`, `RevokeApproval`, l'extension M2 `ExpireApprovalBinding` (ADR-0024), `four-eyes` et les seuils OQ-05 sont différés hors MVP-2. Le mode simulé MVP-1 est conservé uniquement en opt-in explicite de test (`simulated_approvals_enabled=True`), jamais pour les approbations réelles.

## Alternatives considérées

1. **Réutiliser `InMemoryApprovalGateway` + `SimulatedApprovalProcessor` pour MVP-2** : aucune durabilité, aucune identité, aucune preuve d'audit ; rejeté.
2. **Implémenter tout le cycle M3.2 (expiration/révocation/ExpireApprovalBinding) dans MVP-2** : élargit fortement le périmètre sans besoin démontré par le mandat MVP-2 ; différé explicitement.
3. **Authentification OIDC/OAuth dès MVP-2** : OQ-04 non tranchée et hors périmètre ; un port d'identité locale configuré suffit avec limite documentée.
4. **Laisser le workflow écrire ou lire les décisions humaines en direct** : couplage et violation de frontières ; rejeté au profit de ports, outbox/inbox et pont de composition.
5. **Faire créer les demandes par M2 `RequestArtifactApproval` pour les portes SPEC/PLAN** : M2 ne porte pas le contexte workflow/étape demandé et couple la création de porte à M2 ; l'orchestrateur reste le demandeur via `ApprovalPort`, le pont applique ensuite la décision à M2.

## Conséquences

**Positives** : décisions humaines durables, attribuées, immuables et auditables ; frontières préserver ; reprise fiable après interruption ; CLI exploitable sans API/UI ; migration réversible et contraintes fortes.

**Négatives / limites** : identité locale sans authentification réelle ; pas d'expiration/révocation ni de `ExpireApprovalBinding` dans MVP-2 ; pas de `four-eyes` ; l'adaptateur `ApprovalGateway.request_approval` M2 n'est pas le chemin de création des portes (création par l'orchestrateur via `ApprovalPort`) ; ces points restent à traiter avant un M3.2 complet en production.
