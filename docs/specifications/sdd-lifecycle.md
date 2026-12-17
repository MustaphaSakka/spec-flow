# Cycle Spec-Driven Development

SpecFlow matérialise un cycle documentaire explicite et traçable. Chaque maillon est un **artefact versionné, immuable**, produit par un acteur identifié (agent ou humain), validé selon un schéma, et relié aux versions amont/aval dont il dérive.

## 1. Cycle

```mermaid
flowchart LR
    ISSUE["Issue GitHub\n(snapshot)"] --> PRD["PRD\nProduct Agent"]
    PRD --> SPEC["Specification\nSpecification Agent"]
    SPEC --> PLAN["Implementation Plan\nArchitecture + Planning Agents"]
    PLAN --> CODE["Code\nCoding Agent\n(branche + commits)"]
    CODE --> TESTS["Tests\nTesting Agent"]
    TESTS --> EVIDENCE["Evidence\n(résultats réels,\ncommit hash)"]
    EVIDENCE --> PR["Pull Request\nPR Agent"]
    PR --> MERGE["Revue et fusion humaines\n(hors SpecFlow)"]

    CODE -.-> REVIEW["Review Report\nReview Agent (contrôle)"]
    SPEC -.-> REVIEW
    EVIDENCE -.-> REVIEW
    REVIEW --> PR

    classDef gate fill:#ffd966,stroke:#b38f00,color:#000
    SPEC -.->|"porte conditionnelle<br/>SPEC"| G1["Approbation humaine"]:::gate
    PLAN -.->|"porte conditionnelle<br/>PLAN"| G2["Approbation humaine"]:::gate
    PR -.->|"porte conditionnelle<br/>PR"| G3["Approbation humaine"]:::gate
```

Les portes sont **conditionnelles** : la politique de risque décide si elles s'appliquent (voir [`governance.md`](../security/governance.md)). Aucune étape aval ne peut consommer une version non validée.

## 2. Artefacts et schémas

| Artefact (`ArtifactType`) | Producteur | Contenu minimal obligatoire | Validations | Approbation humaine |
|---|---|---|---|---|
| `ISSUE` (snapshot) | Ingestion (données externes) | Dépôt, numéro, titre, corps, labels, auteur, date de capture | Présence et format ; contenu marqué non fiable | Non |
| `PRD` | Product Agent | Problème, objectifs, non-objectifs, acteurs, cas d'usage, exigences préliminaires, hypothèses, questions ouvertes | Schéma, sections obligatoires, non-vide | Non par défaut (peut être requis par politique) |
| `SPECIFICATION` | Specification Agent | Exigences numérotées (`SPEC-xxx`) avec formulation normative, scénarios d'acceptation Given/When/Then, cas limites, hors-périmètre | Schéma, chaque exigence a ≥ 1 scénario testable, identifiants uniques, pas de contradiction interne signalée | Porte `SPEC` si politique |
| `IMPLEMENTATION_PLAN` | Planning Agent (+ notes Architecture Agent) | Tâches ordonnées et vérifiables, fichiers/composants concernés, stratégie de tests par exigence, risques, impacts de contrat | Schéma, chaque exigence `SPEC-xxx` couverte par ≥ 1 tâche, tâches atomiques | Porte `PLAN` si politique |
| `CODE_CHANGE` | Coding Agent | Références branche + `base_commit` + `head_commit`, résumé, exigences→fichiers, notes d'implémentation | Commit existe sur branche du workflow, diff non vide ou justification, pas de chemin hors workspace | Via porte `PR` (et revue) |
| `TEST_EVIDENCE` | Testing Agent / runner | Commit testé, commandes, codes de sortie, résultats par test, couverture si dispo, environnement, exécutant | Provient du runner isolé, lié au `head_commit`, résultats cohérents | Porte `PR` si politique |
| `REVIEW_REPORT` | Review Agent | Commit revu, constats (`file`, `line`, `severity`, `category`, `message`, `blocking`), conclusion `PASS`/`CHANGES_REQUESTED` | Invocation distincte du Coding Agent, constats localisés, conclusion cohérente avec les blocages | Porte `PR` si politique |
| `PULL_REQUEST` | PR Agent | Titre, description SDD (résumé, exigences, tests, risques, approbations, liens), branche source/cible, URL/n° PR | Portes requises satisfaites, approbations valides, PR GitHub existante ou créée | Fusion humaine obligatoire (hors SpecFlow) |

> Les schémas détaillés (JSON Schema / Pydantic) seront définis en M1 à partir de ces contenus minimaux, dans le respect du versionnement (`schemaVersion`). **M2** précise le catalogue canonique complet (7 types) et les schémas dans [`sdd-artifacts.md`](sdd-artifacts.md).

## 3. Statuts et cycle de vie d'un artefact

> **Raffinement M2 (Production SDD Engine)** : le cycle de vie canonique devient `DRAFT → VALIDATED → APPROVED → SUPERSEDED`. `PENDING_APPROVAL` et `REJECTED` décrivent l'état d'une demande/décision dans `Human Approval`, pas le statut de l'artefact. Voir [`sdd-artifacts.md`](sdd-artifacts.md) et [`sdd-engine.md`](../architecture/sdd-engine.md).

```mermaid
stateDiagram-v2
    [*] --> DRAFT: création / nouvelle version
    DRAFT --> DRAFT: validation FAILED / NEEDS_REVIEW
(rapport immuable, statut inchangé)
    DRAFT --> VALIDATED: validations déterministes PASSED
(et revue requise complétée)
    VALIDATED --> APPROVED: mode HUMAN (décision valide liée au hash)
ou POLICY_AUTO (décision de politique tracée)
    VALIDATED --> VALIDATED: décision humaine rejetée
(ou demande expirée/révoquée)
    APPROVED --> SUPERSEDED: nouvelle version approuvée
    note right of APPROVED
        freshness = FRESH | STALE (dérivé)
        Une approbation expirée ou révoquée rend la version
        non utilisable (approval_valid=false) sans réécrire l'historique.
    end note
```

- **Brouillon (DRAFT)** : proposé par un agent/humain autorisé, non consommable ; validations échouées ou en attente de revue laissent dans cet état.
- **Validé (VALIDATED)** : conforme aux validations structurelle, dépendances/profil et métier (plus revue exigée) ; prêt pour l'approbation ou l'usage si le type est `NOT_APPLICABLE` (`ValidationReport`).
- **Approuvé (APPROVED)** : validé et, selon le mode, approuvé par un humain via `ApprovalBinding` liée au hash exact, ou par décision de politique tracée.
- **Remplacé (SUPERSEDED)** : une version plus récente est approuvée ; l'ancienne reste lisible, immutable et auditable. Les dépendants deviennent `STALE` (voir `sdd-engine.md`).

Le `ValidationReport` est un artefact immuable produit par le moteur, jamais approuvé, et référencé par la version validée. L'approbation d'un artefact est distincte de la validation d'une transition de workflow.

## 4. Versionnement

- **Immuabilité** : une version publiée n'est jamais modifiée. Toute révision → nouvelle version (`versionNumber + 1`) avec un nouveau `contentHash` (SHA-256 du contenu canonique).
- **Déduplication** : si le contenu canonique est identique à la version précédente, aucune nouvelle version n'est créée ; la version existante est référencée.
- **Configuration requise** : en cas de changement de contenu (jamais en place), le lien `supersedes` pointe vers la version remplacée ; la chaîne est acyclique.
- **Référence stable** : toute interaction inter-module utilise `ArtifactRef = {artifactId, version, contentHash}` ; un `artifactId` identifie l'artefact logique à travers ses versions.
- **Version de schéma** : chaque version porte `schemaVersion` ; une évolution de format produit une nouvelle version de schéma et, si incompatible, une nouvelle version d'artefact.
- **Invalidation aval** : le remplacement d'une version approuvée invalide les approbations existantes et rend obsolètes les sorties aval fondées sur elle (plan, code, preuves) ; l'orchestrateur ramène le workflow à l'étape requise.
- **Stockage** : métadonnées dans PostgreSQL (`specification`), contenu dans un magasin d'objets adressé par hash ; la vérification d'intégrité recalcule le hash.

## 5. Traçabilité

### Liens de lignée (`ArtifactLink.relation`)

| Relation | Signification | Exemple |
|---|---|---|
| `DERIVES_FROM` | Dérive d'une version amont | PRD v1 → Issue snapshot |
| `SUPERSEDES` | Remplace une version | Specification v2 → Specification v1 |
| `IMPLEMENTS` | Implémente une exigence/artefact | CodeChange → Specification v1 / `SPEC-004` |
| `VERIFIES` | Vérifie une exigence/artefact | TestEvidence → Specification v1 / `SPEC-004` |
| `REVIEWS` | Évalue un changement | ReviewReport → CodeChange (head commit) |
| `REFERENCES` | Référence contextuelle | ImplementationPlan → ArchitectureNotes |
| `PACKAGES` | Regroupe pour la PR | PullRequest → {Specification, Plan, Evidence, ReviewReport, Approvals} |

### Chaîne de traçabilité complète

```
Issue #42 (snapshot)
  └─ PRD v1
       └─ Specification v1 (SPEC-001..SPEC-007)  [Approbation ap_...]
            ├─ ImplementationPlan v1 (tâches T1..T9)
            │    └─ CodeChange (branch specflow/wf_..., base→head commit)
            │         └─ TestEvidence (commit head, tests → SPEC-xxx)
            │              └─ ReviewReport (commit head, PASS)
            │                   └─ PullRequest #123 (description SDD)
            └─ ...
```

### Exigences de traçabilité vérifiées automatiquement

1. Toute exigence `SPEC-xxx` de la spécification approuvée est couverte par ≥ 1 tâche du plan.
2. Toute exigence `SPEC-xxx` est associée à ≥ 1 test exécuté dans `TestEvidence` (hors exigence explicitement marquée non testable avec justification approuvée).
3. Tout test ajouté référence une exigence ou une règle existante.
4. Tout constat bloquant de `ReviewReport` est résolu ou fait l'objet d'une dérogation humaine enregistrée (`Waiver`).
5. La description de PR permet de remonter à l'Issue, la spécification approuvée, le plan, le commit et les preuves.
6. Les écarts de traçabilité bloquent la porte qualité `TRACEABILITY` (dérogation possible).

## 6. Validation

- **Validation syntaxique** : conformité au schéma JSON/Pydantic du type et de la `schemaVersion`.
- **Validation de complétude** : sections obligatoires, identifiants uniques, non-vacuité.
- **Validation sémantique** : liens vers des `ArtifactRef` existants et valides ; pour la spécification, scénario par exigence et absence de doublons ; pour le plan, couverture des exigences ; pour la revue, cohérence conclusion/constats.
- **Validation croisée** : hachage, cohérence commit/branche, provenance complète.
- Un artefact invalide reste `DRAFT` ou passe `REJECTED` ; il ne peut ni être approuvé ni alimenter une étape aval.

## 7. Provenance

Chaque version porte :

| Champ | Description |
|---|---|
| `origin` | `AGENT` ou `HUMAN` |
| `agentId`, `agentVersion` | Si produit par un agent |
| `promptVersion`, `modelRef` | Si LLM impliqué |
| `invocationId` | Lien vers la trace d'invocation |
| `actorId` | Si produit par un humain |
| `workflowRunId`, `stepName` | Contexte d'exécution |
| `createdAt` | Horodatage |
| `schemaVersion` | Version du schéma de contenu |

La provenance est immuable avec la version et permet de rejouer/analyser toute décision.

## 8. Lien avec OpenSpec

OpenSpec est le référentiel de spécifications vivantes de SpecFlow lui-même : `openspec/specs/` décrit le comportement actuel du produit ; chaque changement passe par `openspec/changes/<nom>/` (`proposal → specs → design → tasks`) puis archivage. Pour les dépôts cibles traités par SpecFlow, le cycle SDD ci-dessus s'applique aux artefacts générés ; une intégration optionnelle avec des fichiers de spécification présents dans le dépôt cible (lecture) est une évolution possible, non requise en M0.

## 9. Exemple de parcours avec révision

1. Product Agent publie PRD v1 (validé).
2. Specification Agent publie Specification v1 (validée) ; politique → porte `SPEC`.
3. Un humain rejette avec le motif « `SPEC-003` non testable ».
4. Le Specification Agent publie Specification v2 (supersedes v1) ; la demande d'approbation v1 devient obsolète.
5. Un humain approuve v2 (hash H2). L'approbation est liée à H2.
6. Le plan référence H2 ; toute modification ultérieure de la spécification invaliderait l'approbation et renverrait le workflow en revue.
