# C4 — Niveau 2 : Conteneurs

Vue des conteneurs déployables de SpecFlow et de leurs interactions avec les systèmes externes. Le cœur applicatif est un **monolithe modulaire** exécuté sous deux rôles (API et worker) partageant le même code.

```mermaid
flowchart TB
    classDef person fill:#08427b,stroke:#052e56,color:#ffffff
    classDef container fill:#438dd5,stroke:#2e6295,color:#ffffff
    classDef store fill:#2b7a4b,stroke:#1d5233,color:#ffffff
    classDef external fill:#666666,stroke:#404040,color:#ffffff

    user["👤 Auteur / Approbateur / Mainteneur / Opérateur"]:::person

    subgraph SYS["SpecFlow"]
        api["Conteneur : API d'entrée\nFastAPI (Python 3.12)\nWebhooks GitHub, commandes,\nrequêtes d'approbation"]:::container
        worker["Conteneur : Worker d'orchestration\net runtime d'agents\nMachine à états, planification,\ninvocations LLM, politiques d'outils"]:::container
        pg[("PostgreSQL\nSource de vérité\nSchémas par module,\noutbox, audit, artefacts (méta)")]:::store
        obj[("Stockage d'objets\nContenus d'artefacts\nadressés par hash (SHA-256)")]:::store
        prompts["Registre de prompts\n(versionnés, immuables)\n— peut être un module/objet"]:::container
    end

    gh["GitHub\nIssues, dépôts, PR"]:::external
    llm["Fournisseurs LLM"]:::external
    sbx["Runtime de bac à sable\nÉphémère, isolé"]:::external
    idp["Fournisseur d'identité"]:::external
    sec["Gestionnaire de secrets"]:::external
    obs["OpenTelemetry Collector\n+ Langfuse (optionnel)"]:::external

    user -->|"HTTPS\napprobations, opérations"| api
    user -->|"consulte/fusionne PR"| gh
    gh -->|"webhooks signés"| api

    api -->|"commandes idempotentes\n(transaction)"| pg
    api -->|"vérifie identité"| idp

    worker -->|"réclame étapes, transitions\n(leases, SKIP LOCKED)"| pg
    worker -->|"écrit/lit artefacts"| obj
    worker -->|"lit définitions de politiques"| pg
    worker -->|"résout prompt versionné"| prompts
    worker -->|"crée branche / commit / PR\n(lit Issues, dépôt)"| gh
    worker -->|"appels structurés"| llm
    worker -->|"exécute code/tests"| sbx
    worker -->|"secrets juste à temps\n(adaptateur uniquement)"| sec
    worker -->|"traces, métriques, logs expurgés"| obs
    api -->|"traces, métriques, logs"| obs

    worker -.->|"déclenche envoi<br/>webhooks internes / événements"| api
```

## Description des conteneurs

| Conteneur | Technologie | Responsabilité | Ne fait pas |
|---|---|---|---|
| **API d'entrée** | FastAPI, Python 3.12 | Recevoir webhooks signés GitHub, valider et enregistrer des commandes idempotentes, exposer les commandes d'approbation et d'exploitation (contrat différé), authentifier les humains via IdP | Ne contient pas de logique métier ; ne pilote pas les transitions directement |
| **Worker d'orchestration & runtime d'agents** | Python 3.12 (même base de code) | Réclamer les étapes dues, appliquer la machine à états, invoquer les agents avec contexte borné, exécuter les politiques d'outils, appeler LLM/GitHub/sandbox via ports, persister résultats et outbox | N'expose pas d'API publique ; ne fusionne jamais de PR |
| **PostgreSQL** | PostgreSQL 16+ | Source de vérité : workflows, commandes idempotentes, outbox, événements, invocations, métadonnées d'artefacts, demandes/décisions d'approbation, politiques, audit chaîné | Ne stocke pas les gros contenus d'artefacts ni les secrets |
| **Stockage d'objets** | S3-compatible (FS en dev) | Contenus immuables d'artefacts adressés par hash, logs volumineux de preuves | Pas de logique métier ; accès par adapter `ArtifactStore` |
| **Registre de prompts** | Versionné dans le dépôt ou table dédiée immuable | Résolution d'une version exacte de prompt par identifiant | Ne contient aucun secret ni donnée client |

> **M2** : le conteneur applicatif hébergera le module `specification` (Production SDD Engine) décrit dans [`sdd-engine.md`](sdd-engine.md) ; aucun conteneur supplémentaire n'est introduit.

> **M3** : le monolithe hébergera en plus les modules `workflow`, `human_approval` et `event_delivery` (workers de consommation/relais) ; aucun conteneur supplémentaire ni broker n'est introduit. Voir [`event-delivery.md`](event-delivery.md).

## Choix structurants

- **API et worker séparés par rôle, pas par service** : même artefact applicatif, scales indépendants ; la cohérence passe par PostgreSQL (le worker poll l'outbox et les états ; l'API écrit des commandes).
- **Pas de broker de messages en v0** : l'outbox transactionnel et `SELECT ... FOR UPDATE SKIP LOCKED` assurent fiabilité et concurrence. Un port `EventPublisher` permet d'ajouter un bus plus tard sans changer le domaine (ADR-0003).
- **Contenu vs métadonnées** : PostgreSQL porte l'intégrité référentielle et les hashes ; le stockage objet porte les contenus adressés par hash.
- **Séparation des secrets** : seuls les adaptateurs (GitHub, LLM, stockage) accèdent au gestionnaire de secrets ; jamais les prompts ni les artefacts.
- **Observabilité hors bande** : l'export OTLP/X et l'adaptateur Langfuse sont optionnels et découplés du chemin critique.

## Flux de données principal

1. L'API reçoit un webhook GitHub signé, valide la signature, crée une commande idempotente (`POST /webhooks` cible non implémentée en M0).
2. Le worker réclame l'étape, charge le `WorkflowRun`, évalue la politique, invoque le runtime d'agent.
3. Le runtime construit le contexte (artefacts référencés par hash), appelle le LLM et exécute les outils autorisés dans le bac à sable.
4. La sortie structurée validée est publiée comme version d'artefact ; l'orchestrateur persiste l'état, l'événement et l'outbox dans une même transaction.
5. Aux portes requises, le workflow se suspend ; la décision humaine revient par l'API et débloque la transition.
6. Le PR Agent crée la branche, les commits puis la Pull Request via l'adaptateur GitHub (idempotent).

## Déploiement

```mermaid
flowchart LR
    LB["Ingress / TLS"] --> API1["API replicas"]
    API1 --> PG[(PostgreSQL primaire\n+ sauvegardes)]
    W1["Worker replicas"] --> PG
    W1 --> OBJ[(Stockage objet)]
    W1 --> SBXPOOL["Pool d'exécuteurs\nde bac à sable"]
    API1 --> OTLP["Collecteur OTLP"]
    W1 --> OTLP
    OTLP --> LF["Langfuse / backend\nobservabilité"]
    W1 --> EXT["GitHub · LLM · Secrets"]
```

Les workers sont sans état local : un crash est rattrapé par expiration des leases et reprise depuis la base. Les bac à sable sont créés à la demande et détruits après chaque exécution.
