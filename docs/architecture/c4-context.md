# C4 — Niveau 1 : Contexte système

SpecFlow est un système logiciel qui transforme une GitHub Issue en Pull Request préparée et documentée, sous contrôle humain.

```mermaid
flowchart TB
    classDef person fill:#08427b,stroke:#052e56,color:#ffffff
    classDef system fill:#1168bd,stroke:#0b4884,color:#ffffff
    classDef external fill:#666666,stroke:#404040,color:#ffffff
    classDef boundary fill:none,stroke:#999999,stroke-dasharray: 5 5

    author["👤 Auteur d'Issue\nDécrit le besoin dans une Issue"]:::person
    approver["👤 Relecteur / Approbateur\nValide spécifications, plans, PR"]:::person
    maintainer["👤 Mainteneur\nConfigure dépôts, politiques,\nfusionne les PR"]:::person
    operator["👤 Opérateur plateforme\nExploite, surveille, arbitre"]:::person

    subgraph SF["SpecFlow — Système"]
        SFDESC["Automatise le cycle SDD\nIssue → PRD → Specification → Plan → Code → Tests → Evidence → PR\nOrchestration déterministe + agents spécialisés + validations humaines"]:::system
    end

    gh["GitHub\nIssues, dépôts, Pull Requests\n(git + API)"]:::external
    llm["Fournisseurs LLM\nGénération et analyse\n(structurées)"]:::external
    sandbox["Runtime de bac à sable\nExécution isolée code/tests"]:::external
    idp["Fournisseur d'identité\nAuthentification des humains"]:::external
    obs["Plateforme d'observabilité\nOpenTelemetry / Langfuse"]:::external
    secrets["Gestionnaire de secrets\nClés GitHub, LLM, accès"]:::external

    author -->|"crée une Issue, commente"| gh
    gh -->|"webhooks Issue/PR\n(contenu non fiable)"| SFDESC
    SFDESC -->|"lit Issue, crée branche et PR\nuploade commits (non fiable)"| gh

    approver -->|"consulte demandes,\napprouve / rejette"| SFDESC
    SFDESC -->|"demandes d'approbation\ncontexte SDD + hash"| approver

    maintainer -->|"configure dépôts, politiques\net portes qualité"| SFDESC
    maintainer -->|"revoit et fusionne les PR"| gh

    operator -->|"surveille, annule, escalade,\ngère budgets et fournisseurs"| SFDESC

    SFDESC -->|"requêtes LLM\n(prompts versionnés + contexte borné)"| llm
    llm -->|"sorties structurées\n(coût, tokens, latence)"| SFDESC

    SFDESC -->|"exécute commandes/tests"| sandbox
    sandbox -->|"résultats, logs, preuves"| SFDESC

    SFDESC -->|"vérifie identité et rôles"| idp
    SFDESC -->|"traces, métriques, logs expurgés"| obs
    SFDESC -->|"lit secrets juste à temps"| secrets
```

## Acteurs

| Acteur | Objectif principal | Interaction avec SpecFlow |
|---|---|---|
| Auteur d'Issue | Obtenir un changement à partir d'un besoin décrit | Ouvre l'Issue dans GitHub ; suit l'avancement et répond aux questions |
| Relecteur / Approbateur | Garantir que le changement est correct et acceptable | Reçoit des demandes contextualisées, approuve ou rejette en connaissance du hash d'artefact |
| Mainteneur | Garder le contrôle du dépôt et des règles | Configure dépôts, politiques de risque, portes qualité ; fusionne les PR |
| Opérateur plateforme | Maintenir le service fiable, sûr et maîtrisé | Surveille exécutions, coûts, incidents ; annule, escalade, gère fournisseurs et secrets |

## Systèmes externes

| Système | Échange | Confiance |
|---|---|---|
| GitHub | Lecture Issues/dépôt, création de branche/commit/PR, webhooks | Partiellement hostile : le contenu (issues, commentaires, fichiers) est non fiable |
| Fournisseurs LLM | Appels de génération/analyse avec consignes versionnées | Tiers : données classifiées, fournisseurs autorisés uniquement |
| Runtime de bac à sable | Exécution isolée de code, commandes, tests | Non fiable par construction : code du dépôt potentiellement hostile |
| Fournisseur d'identité | Authentification des approbateurs et opérateurs | Autorité d'identité de confiance |
| Plateforme d'observabilité | Export traces, métriques, logs | Données expurgées uniquement |
| Gestionnaire de secrets | Résolution juste à temps des secrets | Autorité de secrets de confiance, hors portée des agents |

## Frontières du système

**Dans SpecFlow** : ingestion des commandes, orchestration et persistance des workflows, gestion des artefacts SDD, exécution des agents et application des politiques d'outils, demandes/décisions d'approbation (stockage et contrôle d'autorisation), intégration GitHub, évaluation qualité, audit, observabilité.

**Hors SpecFlow** : hébergement Git et revue/fusion GitHub, inférence des modèles LLM, exécution effective du bac à sable (fourni comme infrastructure), gestion des identités, plateforme d'observabilité, stockage des secrets.

## Hypothèses

- Un humain fusionne toujours la Pull Request : SpecFlow n'a ni le rôle ni la permission de fusionner.
- Le contenu GitHub (Issue, commentaires, fichiers) et les sorties d'outils sont non fiables.
- Les fournisseurs LLM peuvent être remplacés ; aucun modèle n'est requis en dur.
