# Exigences — SpecFlow

Ce document recense les exigences fonctionnelles (FR) et non fonctionnelles (NFR) de haut niveau. Chaque exigence est rattachée à une capacité OpenSpec (`openspec/changes/m0-architecture-cadrage/specs/<capacité>/spec.md`) qui la détaille en comportements testables.

## 1. Exigences fonctionnelles

### 1.1 Ingestion et cycle de vie du workflow

| ID | Exigence | Capacité |
|---|---|---|
| FR-01 | Le système SHALL créer un workflow à partir d'une GitHub Issue éligible d'un dépôt configuré. | `workflow-orchestration` |
| FR-02 | L'orchestrateur SHALL être l'unique propriétaire des transitions d'état et appliquer uniquement les transitions autorisées. | `workflow-orchestration` |
| FR-03 | L'état d'un workflow SHALL être persisté durablement avant tout effet de bord et reprenable après arrêt brutal. | `workflow-orchestration` |
| FR-04 | Les commandes et étapes SHALL être idempotentes ; les événements internes MUST être livrés au moins une fois avec déduplication chez les consommateurs. | `workflow-orchestration` |
| FR-05 | Le workflow SHALL gérer les erreurs transitoires par nouvelle tentative bornée et les erreurs permanentes par échec explicite (`FAILED`). | `workflow-orchestration` |
| FR-06 | Le système SHALL permettre l'annulation d'un workflow et le respect de budgets (tokens, coût, durée). | `workflow-orchestration` |

### 1.2 Exécution des agents

| ID | Exigence | Capacité |
|---|---|---|
| FR-07 | Chaque agent SHALL recevoir un contexte explicite borné et produire une sortie structurée conforme à un schéma versionné. | `agent-execution` |
| FR-08 | Chaque agent SHALL disposer d'outils en liste blanche limités à la portée de l'invocation ; tout appel hors politique MUST être refusé et audité. | `agent-execution` |
| FR-09 | Chaque invocation SHALL tracer agent, versions (agent, prompt, modèle), hash des entrées/sorties, outils, latence, tokens et coût. | `agent-execution` |
| FR-10 | Les agents SHALL couvrir huit rôles : Product, Specification, Architecture, Planning, Coding, Testing, Review, PR. | `agent-execution` |

### 1.3 SDD et artefacts

| ID | Exigence | Capacité |
|---|---|---|
| FR-11 | Le système SHALL matérialiser la chaîne `Issue → PRD → Specification → Implementation Plan → Code → Tests → Evidence → Pull Request`. | `specification-management` |
| FR-12 | Les artefacts SHALL être versionnés, immuables et porter la provenance de leur production. | `specification-management` |
| FR-13 | Chaque exigence approuvée SHALL être traçable vers les tâches, le code, les tests et les preuves ; les écarts MUST être signalés. | `specification-management`, `quality-review` |
| FR-14 | Un artefact invalide MUST ne pas pouvoir alimenter une étape aval ; une nouvelle version MUST invalider les validations aval obsolètes. | `specification-management` |

### 1.4 Validation humaine

| ID | Exigence | Capacité |
|---|---|---|
| FR-15 | La politique SHALL déterminer les portes d'approbation humaine selon le risque ; les changements sensibles MUST toujours exiger une approbation. | `human-approval` |
| FR-16 | Une approbation SHALL être liée au hash exact de l'artefact, à un humain autorisé, avec échéance et possibilité de révocation. | `human-approval` |
| FR-17 | Un rejet SHALL renvoyer le workflow vers l'étape de révision avec le motif fourni, sans création de PR. | `human-approval` |
| FR-18 | Un agent SHALL NOT approuver ni fusionner ; la fusion d'une PR MUST rester humaine. | `human-approval`, `code-repository` |

### 1.5 Code, qualité et PR

| ID | Exigence | Capacité |
|---|---|---|
| FR-19 | Chaque workflow SHALL travailler dans un espace Git isolé sur une branche dédiée, sans écriture sur branche protégée. | `code-repository` |
| FR-20 | La création de PR SHALL être conditionnée aux portes qualité et approbations requises, avec description SDD complète. | `code-repository`, `quality-review` |
| FR-21 | Les preuves de tests SHALL provenir d'exécutions réelles tracées dans un environnement isolé. | `quality-review` |
| FR-22 | La revue de code SHALL produire des constats structurés et bloquants le cas échéant ; la boucle de correction MUST être bornée. | `quality-review` |

### 1.6 Gouvernance, sécurité, observabilité

| ID | Exigence | Capacité |
|---|---|---|
| FR-23 | Les contenus non fiables (Issue, dépôt, sorties d'outils) SHALL être traités comme données non exécutables ; seuls prompts système et politiques opérateur portent des instructions. | `governance-security` |
| FR-24 | Les secrets MUST NOT apparaître dans les prompts, artefacts, logs ou dépôts ; ils SHALL être injectés juste à temps. | `governance-security` |
| FR-25 | Les opérations sensibles SHALL être soumises à une décision de politique auditée, et les opérations à risque élevé à une approbation humaine. | `governance-security` |
| FR-26 | Le système SHALL tenir un journal d'audit append-only infalsifiable. | `governance-security` |
| FR-27 | Chaque exécution SHALL être traçable de bout en bout (workflow, étapes, agents, LLM, outils) et mesurable en latence, tokens et coût. | `observability-evaluation` |
| FR-28 | Les prompts SHALL être versionnés et les agents évalués hors ligne et en ligne. | `observability-evaluation` |

### 1.7 Ingestion GitHub (M1)

| ID | Exigence | Capacité |
|---|---|---|
| FR-29 | Le système SHALL recevoir les webhooks GitHub via un point d'entrée HTTP conservant le corps brut et vérifier la signature HMAC SHA-256 avant tout parsing. | `github-integration` |
| FR-30 | Le système SHALL valider strictement en-têtes et payload et refuser les requêtes malformées ou les dépôts/installations non autorisés. | `github-integration` |
| FR-31 | Le système SHALL activer une Issue selon une politique opt-in par label dédié configurable par dépôt, sur événements `issues` déclenchants. | `github-integration` |
| FR-32 | Le système SHALL normaliser l'Issue en snapshot borné en traitant son contenu comme non fiable, et garantir l'idempotence des livraisons et l'unicité par Issue. | `github-integration` |
| FR-33 | Le système SHALL persister atomiquement livraison, intake et événement `WorkflowRequested.v1` dans l'outbox PostgreSQL, sans créer de `WorkflowRun` en M1. | `github-integration` |
| FR-34 | Le système SHALL journaliser les traitements et refus avec corrélation, sans secret ni contenu d'Issue, et retourner des codes HTTP explicites. | `github-integration` |

### 1.8 Production SDD Engine (M2)

| ID | Exigence | Capacité |
|---|---|---|
| FR-35 | Le moteur SHALL fournir un catalogue versionné de types d'artefacts et des profils déclarant types requis/optionnels sans imposer tous les types. | `specification-management` |
| FR-36 | Le moteur SHALL versionner et hasher de façon canonique les artefacts (JSON canonique, SHA-256), avec versions immuables et cycle `DRAFT → VALIDATED → APPROVED → SUPERSEDED`. | `specification-management` |
| FR-37 | Le moteur SHALL exécuter des validations structurelles, de dépendances/profil et métier déterministes et produire des rapports de validation immuables. | `specification-management` |
| FR-38 | L'analyse sémantique LLM SHALL être strictement consultative et ne jamais décider seule de la conformité ; la revue humaine s'applique si la politique l'exige. | `specification-management` |
| FR-39 | Le moteur SHALL maintenir un graphe de traçabilité typé (éléments internes + références externes) et calculer couverture, exigences non couvertes et tâches orphelines. | `specification-management` |
| FR-40 | Le moteur SHALL propager l'obsolescence (`STALE`) aux dépendants lorsqu'une version amont est remplacée, sans réécrire l'historique. | `specification-management` |
| FR-41 | Les approbations d'artefacts SHALL être liées au hash exact via Human Approval, avec expiration/révocation/réapprobation, distinctes des transitions de workflow. | `specification-management`, `human-approval` |
| FR-42 | Les agents SHALL utiliser des contrats applicatifs explicites avec provenance, permissions par rôle, idempotence et concurrence optimiste ; toute approbation/validation par agent est interdite. | `specification-management` |
| FR-43 | Le moteur SHALL persister transactionnellement dans PostgreSQL avec outbox, stocker les contenus via un port adressé par hash et journaliser les opérations sensibles en append-only. | `specification-management` |
| FR-44 | Le moteur SHALL être indépendant d'OpenSpec et traiter tout contenu d'artefact comme une donnée non fiable (protection contre injections, HTML/script, bornes). | `specification-management`, `governance-security` |

### 1.9 Workflow Orchestration & Human Approval (M3)

| ID | Exigence | Capacité |
|---|---|---|
| FR-45 | Le système SHALL consommer les outbox M1/M2/M3 via un relais et une inbox transactionnelle avec livraison at-least-once et effets métier idempotents. | `event-delivery` |
| FR-46 | La consommation SHALL supporter leases/fencing, retry borné avec backoff/jitter, Dead Letter Queue, recovery après redémarrage et reconciliation. | `event-delivery` |
| FR-47 | L'orchestrateur SHALL créer un `WorkflowRun` idempotent depuis `WorkflowRequested.v1`, garantir un seul workflow actif par Issue et appliquer la machine à états M0 avec gardes explicites. | `workflow-orchestration` |
| FR-48 | L'orchestrateur SHALL gérer étapes, tentatives, leases/heartbeat/timeouts, retries, reprise après incident et relance manuelle créant un nouveau cycle lié. | `workflow-orchestration` |
| FR-49 | L'orchestrateur SHALL réagir aux événements SDD et Human Approval via inbox, suspendre aux portes, escalader sur obsolescence/invalidation et ne jamais laisser un agent/LLM piloter l'état. | `workflow-orchestration` |
| FR-50 | Human Approval SHALL gérer des demandes typées (artefact exact ou porte de workflow), décisions humaines authentifiées/autorisées, expiration, révocation et historique auditables. | `human-approval` |
| FR-51 | Human Approval SHALL intégrer le port `ApprovalGateway` du SDD Engine et propager décisions/expirations/révocations via un pont événementiel idempotent sans modifier les contrats M2. | `human-approval`, `specification-management` |
| FR-52 | Le système SHALL fournir l'observabilité M3 (logs/traces corrélés, métriques de lag/retries/DLQ/leases/workflows/approbations) et des alertes sur événements bloqués et workflows/approbations en attente. | `event-delivery`, `workflow-orchestration`, `human-approval`, `observability-evaluation` |

## 2. Exigences non fonctionnelles

### 2.1 Sécurité

| ID | Exigence |
|---|---|
| NFR-SEC-01 | Moindre privilège par défaut : permissions GitHub minimales, jetons courts, outils et données limités au périmètre du workflow. |
| NFR-SEC-02 | Toute exécution de code non fiable MUST se faire dans un bac à sable éphémère, non privilégié, avec limites de ressources et réseau restreint. |
| NFR-SEC-03 | Défense en profondeur contre la prompt injection : la sécurité ne dépend pas de la robustesse du modèle mais de politiques d'outils externes, de la validation de sorties et des portes humaines. |
| NFR-SEC-04 | Traçabilité de sécurité : commandes, décisions de politique, appels d'outils et approbations sont audités et corrélés à une identité. |
| NFR-SEC-05 | Les données transmises aux fournisseurs LLM MUST respecter une classification et une liste de fournisseurs autorisés. |

### 2.2 Fiabilité et intégrité

| ID | Exigence |
|---|---|
| NFR-REL-01 | Le système MUST être reprenable après crash sans perte d'état ni duplication d'effets externes (au plus une PR par workflow et dépôt). |
| NFR-REL-02 | Les artefacts approuvés MUST rester immuables et vérifiables par hash. |
| NFR-REL-03 | Les défaillances d'un agent ou d'un fournisseur LLM MUST rester contenues à l'étape concernée et ne jamais corrompre l'état du workflow. |
| NFR-REL-04 | Les livraisons d'événements et rappels externes MUST supporter la duplication (traitement idempotent). |

### 2.3 Observabilité et coût

| ID | Exigence |
|---|---|
| NFR-OBS-01 | Traces compatibles OpenTelemetry corrélées par `workflow_run_id`, `step_id`, `invocation_id`. |
| NFR-OBS-02 | Coût, tokens et latence attribuables par workflow, étape, agent et modèle ; alertes sur seuils. |
| NFR-OBS-03 | Logs structurés expurgés des secrets et données sensibles. |
| NFR-OBS-04 | Budgets par workflow configurables et appliqués par l'orchestrateur. |

### 2.4 Maintenabilité et évolutivité

| ID | Exigence |
|---|---|
| NFR-MNT-01 | Architecture hexagonale : le domaine ne dépend d'aucun framework, fournisseur LLM, GitHub ou base de données. |
| NFR-MNT-02 | Chaque module possède ses tables et n'accède pas au domaine interne d'un autre module. |
| NFR-MNT-03 | Fournisseurs LLM, stockage d'objets, sandbox, télémétrie et GitHub sont remplaçables via adaptateurs sans modification du domaine. |
| NFR-MNT-04 | Les contrats (artefacts, entrées/sorties d'agents, événements) sont versionnés et compatibles en évolution. |
| NFR-MNT-05 | La complexité opérationnelle reste limitée : un déployable, une base PostgreSQL, pas de broker en v0. |

### 2.5 Performance (objectifs indicatifs, à valider en charge)

| ID | Exigence |
|---|---|
| NFR-PERF-01 | La réception d'une Issue et la création de l'enregistrement de workflow doivent être confirmées en moins de 2 s (hors traitement asynchrone). |
| NFR-PERF-02 | La reprise après validation humaine ne doit pas dépendre d'un processus maintenu en mémoire ; le délai de reprise vise moins de 10 s après réception de la décision. |
| NFR-PERF-03 | Plusieurs workflows doivent pouvoir progresser en parallèle sans verrou global, via réclamation de tâches (`SKIP LOCKED`) et verrou optimiste par workflow. |

### 2.6 Qualité logicielle

| ID | Exigence |
|---|---|
| NFR-QLT-01 | Le domaine et les cas d'application seront couverts par des tests unitaires Pytest dès M1 ; les scénarios de specs OpenSpec serviront de base aux tests d'acceptation. |
| NFR-QLT-02 | Les tests d'architecture vérifieront les règles de dépendance entre modules. |
| NFR-QLT-03 | Les changements de comportement passent par OpenSpec ; les décisions structurantes par ADR. |
