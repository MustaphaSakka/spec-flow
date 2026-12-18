# Hypothèses et questions ouvertes

Ce document distingue les **hypothèses prises en M0** (raisonnables, révisables) des **décisions ouvertes** à arbitrer avant les phases concernées. Aucune question ouverte ne remet en cause le découpage en modules, les specs ou la machine à états ; elles concernent des choix d'implémentation, d'exploitation ou des seuils.

## 1. Hypothèses M0

| ID | Hypothèse | Impact si invalidée |
|---|---|---|
| H-01 | Le volume initial est de l'ordre de quelques workflows simultanés par dépôt, pas des milliers. | Une montée en charge extrême nécessiterait des workers dédiés et éventuellement un bus ; le port `EventPublisher` le permet. |
| H-02 | Un seul déploiement logique (une organisation ou un périmètre) en v0, sans isolation multi-tenant forte. | Multi-tenant → séparation des données, des politiques et des secrets à revoir. |
| H-03 | Les approbateurs sont authentifiés par un fournisseur externe (OIDC ou GitHub) et autorisés par configuration de dépôt. | Un modèle RBAC interne fin nécessiterait un module Identity dédié. |
| H-04 | Le stockage objet S3-compatible (ou système de fichiers en développement) est disponible. | Une alternative conserverait le même port `ContentStore`. |
| H-05 | Le dépôt cible fournit une suite de tests exécutable dans un conteneur ; sinon la qualité se limite aux contrôles disponibles. | Des dépôts sans tests exigeraient une politique de tests générés et une approbation renforcée. |
| H-06 | Les fournisseurs LLM supportent des sorties structurées (JSON schema / tool calling) ou sont encapsulés par l'adaptateur. | Un fournisseur sans sorties structurées imposerait un parseur/validateur renforcé et plus de retries. |
| H-07 | La plateforme dispose d'un runtime de bac à sable (conteneurs ou plus fort) et peut créer des environnements éphémères. | Sinon l'exécution de tests serait reportée ou externalisée en CI. |
| H-08 | Un humain fusionne la PR sur GitHub ; SpecFlow n'a aucun droit de fusion. | Inchangé par mission (exigence non négociable). |
| H-09 | Les artefacts sont en français par défaut (`locale` configurable par politique). | Impact limité aux prompts et validations linguistiques. |
| H-10 | L'OpenSpec installé (schéma `spec-driven`) est la référence de spécification de SpecFlow lui-même. | Un autre outillage SDD serait remplacé uniquement au niveau processus. |

## 2. Points restant à arbitrer

| ID | Question | Options / recommandation | À trancher avant | Impact |
|---|---|---|---|---|
| **OQ-01** | Choix définitif de la sandbox/workspace de production (isolation gVisor/microVM, runners, stockage, limites disque). | Prototype MVP-4 livré : workspace Git isolé par workflow et conteneur Docker durci (non-root, rootfs read-only, réseau désactivé par défaut, limites CPU/mémoire/PID/tmpfs, bind workspace read-only) ; le durcissement définitif (gVisor/microVM, quota disque du bind, pinning digest) et les runners de production restent à arbitrer. Voir ADR-0028. | Avant production | Sécurité, exploitation |
| **OQ-02** | Quels fournisseurs LLM sont autorisés, avec quelles classifications de données et quelle résidence ? | Liste par classification ; recommandation : port `LlmGateway`, fournisseurs approuvés par politique, aucun contenu secret dans les prompts. MVP-3 utilise un adaptateur OpenAI-compatible configurable par environnement ; choix utilisateur documenté pour MVP-3 : `deepseek-v4.1` via OpenCode Go (URL/clé/modèle explicites, aucun défaut codé) ; gouvernance/classification/résidence en production restent à finaliser (ADR-0027). | M1 (avant premiers agents) | Conformité, coût, disponibilité |
| **OQ-03** | Choix du stockage objet en production (S3, GCS, MinIO…) et chiffrement au repos. | Signer un `ContentStorePort` ; `minio`/S3-compatible recommandé pour la portabilité. | M1 | Exploitation, coût |
| **OQ-04** | Authentification des approbateurs : GitHub OAuth/App user-to-server, OIDC d'entreprise (recommandé si existant), ou IdP externe ? | Port `IdentityProviderPort` défini en M3 (ADR-0022) ; choix du fournisseur et de l'UX d'authentification encore ouverts à trancher avant M3.2 en production. MVP-2 utilise uniquement une identité locale configurée par fichier (autorisation locale, pas d'authentification forte), voir ADR-0026. | M3.2 | Sécurité, UX, effort |
| **OQ-05** | Seuils par défaut de classification de risque et politique d'approbation (taille maximale, chemins sensibles, gates par défaut, `four-eyes`). | Port `ApprovalPolicyEvaluator`/politiques versionnées défini en M3 ; valeurs et profil par défaut encore ouverts (recommandation conservatrice M0). MVP-2 n'implémente pas encore `four-eyes`/seuils avancés ; rôles/permissions locaux fail-closed uniquement (ADR-0026). | M3.2 | Gouvernance, friction |
| **OQ-06** | Durées de rétention (artefacts, logs, traces, audit, workspaces, outbox publiées M1/M2/M3, inbox `PROCESSED`, DLQ, workflows, approbations) et exigences de conformité. **Décision préalable à la production ; aucune durée n'est fixée en M3.** Informations nécessaires pour arbitrer : volumes et taux de croissance par table, fenêtre maximale de rejeu/retry/indisponibilité de relais, obligations d'audit/conformité et durée légale, classification/PII (identités approbateurs), coût de stockage, capacités d'archivage/restauration (RPO/RTO), SLA de traitement DLQ. **Interdiction** : aucune purge automatique tant que la politique de rétention n'est pas validée ; jamais de purge `PENDING`/`PROCESSING`/`published_at IS NULL`. Voir `event-delivery.md` §9 et `design.md` D9. | Avant mise en production (aucune purge activée d'ici là) | Coût de stockage, conformité, risque de doublons/audit |
| **OQ-07** | Plateforme d'évaluation : Langfuse seul, jeu d'évaluation maison versionné, ou combine ? | Jeux de référence versionnés dans le dépôt + Langfuse pour l'observabilité/online scores. | M4 (avant mise en prod des agents) | Qualité, coût |
| ~~**OQ-08**~~ **Tranché M1 + M3** | Politique de concurrence par Issue (un seul workflow actif par Issue ? plusieurs ?) et par dépôt. | **M1** : un `IssueIntake`/`WorkflowRequested` par `(repository_id, issue_number)`. **M3** : un seul `WorkflowRun` actif par `(repository_id, issue_number)` via index unique partiel ; courses résolues en doublon idempotent. Voir ADR-0013 et ADR-0021. | M1/M3 ✔ | Concurrence, idempotence |
| ~~**OQ-09**~~ **Tranché M1** | Type de déclenchement : toutes les Issues, labels dédiés, ou opt-in par mainteneur ? | **Décision** : opt-in par label dédié configurable par dépôt (défaut `specflow`), actions `opened`/`labeled`/`reopened`, Issue ouverte, dépôt actif. Voir ADR-0013. | M1 ✔ | Coût, UX |
| **OQ-10** | Les tests ajoutés par le Testing Agent sont-ils committés sur la même branche que le code ? | Recommandation : oui, sur la branche du workflow, avec traçabilité. | M3 | Revue, workflow Git |
| **OQ-11** | Sort des branches/PR en cas d'annulation ou d'échec après création de PR. | Laisser la PR/branche à l'humain (SpecFlow ne ferme pas) vs fermer automatiquement — recommandation : ne pas fermer, signaler. | M2 | Gouvernance, UX |
| **OQ-12** | Choix du framework agentique : aucun en v0 (runtime maison léger) vs LangGraph/autre. | Recommandation : runtime léger sans framework (ADR-0004) ; réévaluer si la complexité des graphes d'agents augmente. | M1 | Maintenabilité |
| ~~**OQ-13**~~ **Tranché M1** | Stratégie de packaging/migrations PostgreSQL (Alembic, etc.) et outillage CI (pytest, lint, type-check). | **Décision** : SQLAlchemy 2.0 Core + psycopg 3 (sync) + Alembic ; Pydantic v2/pydantic-settings ; Pytest + testcontainers + httpx ; Ruff + mypy strict + import-linter ; `uv` recommandé. Voir ADR-0014. | M1 ✔ | Dév/ops |
| **OQ-14** | Langue des prompts et artefacts pour dépôts non francophones. | `locale` par dépôt/politique ; recommandation : anglais par défaut configurable. | M1 | Qualité des sorties |

## 3. Questions ouvertes issues de M1

| ID | Question | Options / recommandation | À trancher avant | Impact |
|---|---|---|---|---|
| **OQ-15** | Comment ré-exécuter un workflow pour une Issue déjà traitée (après terminaison) ? | **M3 (partiel)** : relance **manuelle** `RerunWorkflow` par mainteneur/opérateur depuis un état terminal, créant un nouveau cycle lié (`cycle+1`, clé `manual-rerun:...`). La réactivation automatique depuis GitHub après terminaison reste ouverte (évolution M1/intake nécessaire). Voir ADR-0021. | M3 partiel ; reste M4+ | Idempotence, schéma `issue_intakes`, UX |
| **OQ-16** | Mode de configuration du registre des dépôts autorisés (`registered_repositories`) | Seed par migration/fichier YAML de configuration en M1 ; API d'administration ultérieure. | M1/M2 | Exploitation, sécurité |

## 4. Questions ouvertes issues de M2

| ID | Question | Options / recommandation | À trancher avant | Impact |
|---|---|---|---|---|
| **OQ-17** | Politique de compatibilité et d'évolution des schémas d'artefacts et périmètre exact du Markdown restreint | Fenêtre N/N-1, schémas archivés immuables, dépréciation explicite, migration outillée produisant une nouvelle version ; définir une liste blanche Markdown précise. | Implémentation M2 (schémas) | Compatibilité, validation, effort de migration |
| **OQ-18** | Contrat détaillé de l'analyse sémantique (fournisseur, prompts, seuils, traitement des constats non résolus) | Rester sur un port consultatif ; prompts versionnés ; constats non bloquants seuls ; revue humaine obligatoire si la politique l'exige. À aligner avec OQ-02/OQ-07. | Avant agents/LLM (M4) | Qualité, coût, sécurité |
| **OQ-19** | Profondeur exacte des règles de couverture par profil/type de changement et sémantique de rétractation/correction des liens | Profils versionnés définissant les chemins de couverture requis ; rétractation motivée + nouveau lien ; pas de suppression. | Implémentation M2 (traçabilité) | Traçabilité, friction |
| **OQ-20** | Mode d'administration des schémas, profils et jeux de règles (CLI, API, fichiers versionnés) et rôles autorisés | Publication par mainteneur/opérateur via commande dédiée/outillage contrôlé ; jamais par un agent ; auditée. | Implémentation M2 | Gouvernance, exploitation |

Prérequis ouverts pour la production / le durcissement (M2/M3) : **OQ-03** (stockage objet derrière `ContentStorePort`), **OQ-04** (authentification des approbateurs), **OQ-05** (seuils/approbations par défaut), **OQ-06** (rétention, décision préalable à la production, aucune purge automatique avant validation).

## 5. Questions ouvertes issues de M3

| ID | Question | Options / recommandation | À trancher avant | Impact |
|---|---|---|---|---|
| **OQ-21** | API HTTP/UI publique d'approbation et canaux de notification/alerte (e-mail, chat) | M3 livre services applicatifs et workers seulement ; définir contrat HTTP/UI et notifications en M4/hors périmètre. | M4 | UX, sécurité, effort |
| **OQ-22** | Politique de rejeu DLQ (automatique après déploiement d'adaptateur vs manuel) et rétention des messages rejoués | Rejeu manuel opérateur audité par défaut ; automatique uniquement après validation. | Implémentation M3.1 | Exploitation, risque |
| **OQ-23** | Réconciliation : réparation automatique vs alerte seule pour workflows bloqués/approbations échues | Réparations idempotentes limitées (relance remise/traitement) ; escalade/alerte pour le reste. | Implémentation M3.1 | Fiabilité, risque de transitions indues |
| **OQ-24** | Faut-il enrichir les événements M2 v2 en `correlation_id`/`causation_id` (et `scope_id` partout) ou conserver la résolution par port SDD ? | M3 : utiliser `scope_id` direct quand présent, sinon résoudre via `GetArtifact` avec cache immuable `artifact_scope_index` (1 requête/artefact) ; évaluer M2 v2 additive plus tard. | M4 / évolution M2 | Corrélation, coût requêtes |
| ~~**OQ-25**~~ **Tranché M3** | Valider l'extension additive M2 `ExpireApprovalBinding` (ADR-0024) pour préserver `EXPIRED` lors d'une expiration post-approbation. | **Décision** : extension additive **acceptée** comme exception autorisée à la contrainte de non-modification fonctionnelle de M2 ; distinction `EXPIRED`/`REVOKED` conservée ; commandes existantes inchangées ; tests de non-régression et critères d'acceptation définis dans ADR-0024 ; M3.2 en dépend explicitement. | M3 ✔ | Sémantique d'expiration M2, audit |

## 6. Décisions explicitement tranchées en M0 (rappel)

- Monolithe modulaire hexagonal ; pas de microservices (ADR-0001).
- Orchestrateur déterministe, agents non autonomes (ADR-0002).
- PostgreSQL + outbox transactionnel, pas de broker en v0 (ADR-0003).
- Pas de framework agentique imposé (ADR-0004).
- Artefacts SDD immuables et versionnés, approbations liées au hash (ADR-0005, ADR-0006).
- Approbations humaines conditionnelles par le risque ; fusion toujours humaine (ADR-0006).
- Isolation d'exécution obligatoire pour le code/tests (ADR-0007).
- GitHub App en moindre privilège, jamais de PAT par défaut, jamais de fusion (ADR-0008).
- Observabilité OpenTelemetry + Langfuse optionnel derrière port (ADR-0009).
- État courant + log d'événements, pas d'event sourcing complet (ADR-0010).
- Prompts versionnés immuables et sorties structurées (ADR-0011).

## 7. Conditions de sortie de M0

M0 est considéré validé lorsque :
1. La proposition OpenSpec `m0-architecture-cadrage` est revue et validée (`openspec validate --strict` OK).
2. Les points OQ-01 à OQ-05 ont au moins une orientation retenue avant le démarrage de M1 (les autres peuvent être tranchés avant les phases concernées).
3. Aucun code, agent, orchestrateur ou endpoint n'a été implémenté sans proposition OpenSpec dédiée.
4. La validation explicite de M0 est donnée avant tout démarrage de M1.
