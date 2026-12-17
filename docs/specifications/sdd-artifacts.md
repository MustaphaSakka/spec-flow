# Catalogue des artefacts SDD (Production SDD Engine)

Catalogue canonique du **Production SDD Engine** (M2). Format de persistance et de hash : **JSON canonique `SPEC-CANON-JSON v1`** (voir [`ADR-0015`](../adr/0015-format-canonique-json-content-addressable.md)). Le hash implémenté est `sha256` sur le préfixe de séparation de domaine `specflow:sdd:v1:<artifactType>:<schemaVersion>\n` suivi des octets canoniques. Les schémas sont définis en **JSON Schema 2020-12** versionnés ; les contrats de commande/requête Pydantic v2 miroitent les schémas (parité testée). Les textes riches utilisent un **sous-ensemble Markdown restreint** (sans HTML brut, script ni URL exécutable) à l'intérieur de champs chaîne.

Ce document est la référence de conception M2 ; les schémas JSON Schema définitifs sont un livrable d'implémentation (tâche 1.3).

## 1. Règles communes

### Cycle de vie

```
DRAFT ──(validations requises OK)──▶ VALIDATED ──(mode d'approbation)──▶ APPROVED ──(nouvelle version approuvée)──▶ SUPERSEDED
```

- Une validation échouée ou en attente de revue laisse la version en `DRAFT` ; le `ValidationReport` porte `FAILED` ou `NEEDS_REVIEW`.
- `PENDING_APPROVAL` / `REJECTED` sont des états de demande/décision dans `Human Approval`, pas des statuts de l'artefact.
- Une version publiée n'est **jamais modifiée** ; toute révision crée une nouvelle version (`versionNumber + 1`, `supersedes`).
- Une nouvelle version brouillon ne rétrograde pas la version approuvée courante ; l'ancienne version passe `SUPERSEDED` uniquement quand la nouvelle devient `APPROVED`.
- `freshness` (`FRESH`/`STALE`) est un état dérivé distinct du cycle de vie : il devient `STALE` quand une dépendance directe est `SUPERSEDED`.

### Modes d'approbation

| Mode | Effet | Cas typiques |
|---|---|---|
| `HUMAN` | `VALIDATED → APPROVED` exige une décision humaine valide liée au hash exact via Human Approval | PRD, Functional/Technical Specification, Architecture Document, Implementation Plan (défaut) |
| `POLICY_AUTO` | `VALIDATED → APPROVED` par décision de politique déterministe tracée | Task (défaut surchargeable), types non normatifs configurés |
| `NOT_APPLICABLE` | L'artefact reste `VALIDATED` et n'est jamais soumis à approbation | Validation Report |

### Références d'artefact

`ArtifactRef = {artifactId, version, contentHash, schemaVersion}` — utilisé dans les validations, approbations, liens de traçabilité et événements.

### Identifiants et provenance

- `artifactId` (UUID) : identité stable à travers les versions.
- `version` : entier strictement croissant par artefact ; `ArtifactVersionId` UUID par version.
- `elementKey` : identifiant stable d'un élément traçable dans l'artefact (ex. `REQ-001`, `AC-001-1`, `DECISION-001`), unique dans l'artefact.
- `provenance` : `origin` (`AGENT`/`HUMAN`/`SYSTEM`), `agentId`/`agentVersion`/`invocationId`/`promptVersion`/`modelRef` si agent, `actorId` si humain, `workflowRunId`/`scopeId`, `createdAt`, `schemaVersion`.
- Tout contenu est **non fiable** : il ne peut ni modifier une règle, ni accorder une permission, ni déclencher une approbation.

## 2. Vue d'ensemble du catalogue

| Type (`artifactType`) | Rôle | Producteurs autorisés (défaut) | Dépendances amont typiques | Approbation par défaut | Profil |
|---|---|---|---|---|---|
| `PRD` | Cadrer le problème, les objectifs, le périmètre et les exigences produit | Product Agent, humain (Product/Mainteneur) | Scope, Issue/Référence externe optionnelle | `HUMAN` | Optionnel (requis si profil l'exige) |
| `FUNCTIONAL_SPECIFICATION` | Exigences fonctionnelles normatives et critères d'acceptation vérifiables | Specification Agent, humain | PRD (si requis par profil) | `HUMAN` | Souvent requis |
| `TECHNICAL_SPECIFICATION` | Spécification technique : interfaces, données, contraintes, stratégie de tests | Architecture Agent, Specification Agent, humain | Functional Specification, Architecture Document ou PRD selon profil | `HUMAN` | Requis selon profil |
| `ARCHITECTURE_DOCUMENT` | Contexte technique, décisions d'architecture (`DECISION-*`), alternatives, conséquences | Architecture Agent, humain | Functional/Technical Specification, PRD (selon profil) | `HUMAN` | Optionnel (souvent requis pour changements structurants) |
| `IMPLEMENTATION_PLAN` | Stratégie de mise en œuvre, ordonnancement, risques, couverture des exigences | Planning Agent, humain | Technical Specification et/ou Architecture Document (selon profil), Functional Specification | `HUMAN` | Souvent requis |
| `TASK` | Unité de travail atomique et vérifiable | Planning Agent, humain | Implementation Plan, exigences ciblées | `POLICY_AUTO` (surchargeable) | Requis/enfants du plan |
| `VALIDATION_REPORT` | Preuve immuable d'une exécution de validation | Moteur SDD (système) | Version ciblée + versions de schéma/règles/profil | `NOT_APPLICABLE` | Généré |

> `Issue`, `CodeChange`, `TestEvidence`, `ReviewReport` et `PullRequest` ne sont **pas** des artefacts internes du moteur en M2 : ils sont détenus par leurs contextes respectifs et référencés via `ExternalReference` dans la traçabilité (voir §4).

## 3. Détail par type

### 3.1 `PRD`

- **Contenu minimal** : `problem`, `goals` (≥1), `nonGoals`, `actors`, `useCases`, `constraints`, `assumptions`, `openQuestions`, `scopeReference` (clé de scope/issue).
- **Contraintes** : listes bornées, chaînes bornées, champs texte en Markdown restreint ; `openQuestions` peut être vide ; pas de spécification technique détaillée requise.
- **Dépendances** : aucun amont obligatoire au niveau du PRD ; le profil peut exiger un rattachement au scope/à l'Issue snapshot (référence externe optionnelle).
- **Cycle de vie / approbation** : `HUMAN` par défaut ; `DRAFT` tant que validation structurelle/métier non satisfaite.
- **Versionnement** : révisions par nouvelle version ; approbation liée au hash.

### 3.2 `FUNCTIONAL_SPECIFICATION`

- **Contenu minimal** : `requirements[]` avec `id` stable (`REQ-XXX`), `statement` normatif, `acceptanceCriteria[]` (`AC-XXX`, format Given/When/Then), `edgeCases[]`, `outOfScope[]`, `questions[]`, `sources[]` (refs PRD/externes optionnelles).
- **Contraintes** : au moins une exigence ; identifiants uniques ; chaque exigence a ≥1 critère d'acceptation testable ; pas de doublons d'identifiants ; pas de HTML/script.
- **Dépendances** : PRD si le profil l'exige (`DERIVES_FROM`) ; les exigences sont les nœuds `Requirement` du graphe de traçabilité.
- **Approbation** : `HUMAN` par défaut.
- **Versionnement** : une exigence conserve sa clé stable entre versions désirées ; une clé réutilisée avec un sens modifié est signalée comme écart de stabilité.

### 3.3 `TECHNICAL_SPECIFICATION`

- **Contenu minimal** : `designOverview`, `interfaces[]` (contrats, formats, versions), `dataModel`, `constraints`, `testStrategy`, `securityConsiderations`, `knownRisks`, `references[]` (amont : Functional Specification, Architecture Document).
- **Contraintes** : refs résolues dans le même scope ; interfaces nommées de façon unique ; tailles bornées.
- **Dépendances** : Functional Specification (généralement requis) ; Architecture Document ou PRD selon profil.
- **Approbation** : `HUMAN` par défaut.

### 3.4 `ARCHITECTURE_DOCUMENT`

- **Contenu minimal** : `context`, `decisions[]` (`id` stable `DECISION-XXX`, `title`, `context`, `decision`, `alternatives[]`, `consequences`), `componentImpacts[]`, `risks[]`, `references[]`.
- **Contraintes** : identifiants de décision uniques ; chaque décision a au moins une alternative et une conséquence ; Markdown restreint.
- **Dépendances** : Functional/Technical Specification ou PRD selon profil ; les `ArchitectureDecision` sont des nœuds traçables.
- **Approbation** : `HUMAN` par défaut.

### 3.5 `IMPLEMENTATION_PLAN`

- **Contenu minimal** : `summary`, `steps[]` ou références de `TASK`s, `ordering`, `verificationStrategy`, `risks[]`, `rollback?`, `requirementCoverage[]` (mapping `REQ-*` → tâches), `references[]`.
- **Contraintes** : chaque exigence couverte par ≥1 tâche (selon profil) ; chaque référence de tâche/exigence résolue dans le scope ; pas de cycles de dépendances.
- **Dépendances** : Technical Specification et/ou Architecture Document (selon profil), Functional Specification ; les `TASK` sont des artefacts liés (`DECOMPOSED_INTO` / `DERIVES_FROM`).
- **Approbation** : `HUMAN` par défaut.

### 3.6 `TASK`

- **Contenu minimal** : `taskKey` stable (`TASK-XXX`), `title`, `description`, `requirementRefs[]` (`REQ-*` ou `[]` si `kind: chore`), `kind` (`feature`, `fix`, `test`, `chore`, `docs`), `dependsOn[]` (taskKeys), `verificationCriteria[]`, `expectedTouches[]` (fichiers/composants indicatifs), `choreJustification?` (obligatoire si `kind=chore` et sans exigence).
- **Contraintes** : `kind=chore` avec justification acceptée par règle sinon tâche orpheline ; identifiants uniques ; `dependsOn` sans cycle.
- **Dépendances** : Implementation Plan (`DECOMPOSED_INTO`/`DERIVES_FROM`) et exigences liées ; les tâches sont des nœuds traçables.
- **Approbation** : `POLICY_AUTO` par défaut (surchargeable par profil en `HUMAN`).

### 3.7 `VALIDATION_REPORT`

- **Contenu** : `targetRef` (`ArtifactRef`), `schemaVersion`, `ruleSetVersion`, `profileVersion`, `outcome` (`PASSED`/`FAILED`/`NEEDS_REVIEW`), `deterministicFindings[]` (`code`, `severity`, `path`, `message`, `blocking`), `semanticAdvisory?` (`findings[]`, `model`, `promptVersion`, `inputHashes`, `status`), `engineVersion`, `inputHashes`, `createdAt`, `validationRunId`.
- **Contraintes** : immuable ; produit par le moteur, jamais par un agent ; lié au hash exact de la cible.
- **Cycle de vie** : `VALIDATED` uniquement, jamais `APPROVED`/`SUPERSEDED` par approbation ; une nouvelle validation crée un nouveau rapport.
- **Dépendances** : version d'artefact ciblée, versions de règles/profil/schéma.

## 4. Références externes (hors catalogue interne)

| Type externe | Propriétaire | Champs de référence minimaux |
|---|---|---|
| `CODE_CHANGE` | `code_repository` | `externalId` (branche/commit ou identifiant de changement), `version` (SHA commit), `contentHash`, `sourceContext` |
| `TEST` | `quality_review` | `externalId` (identifiant de test/exécution), `version`, `contentHash`, `sourceContext` |
| `EVIDENCE` | `quality_review` | `externalId` (bundle/report id), `version`, `contentHash`, `sourceContext` |

Le moteur enregistre la référence (idempotente) et l'utilise comme nœud du graphe ; il ne copie pas le contenu métier détenu par ces contextes.

## 5. Profils d'artefacts

Un `ArtifactProfile` versionné est associé à un `SpecificationScope` et précise :
- `requiredTypes[]` et `optionalTypes[]` (sous-ensemble du catalogue) ;
- les liens/dépendances requis par type (ex. `TECHNICAL_SPECIFICATION` requiert `FUNCTIONAL_SPECIFICATION` approuvée) ;
- les surcharges de mode d'approbation par type ;
- les règles de couverture (profondeur de chaîne requise : exigence → tâche → code/test/preuve ; exigences de preuve) ;
- les versions de `ValidationRuleSet` applicables.

Aucun type n'est obligatoire globalement : un profil peut ne requérir que `FUNCTIONAL_SPECIFICATION`, `IMPLEMENTATION_PLAN` et `TASK` ; un autre ajoutera PRD/Architecture/Technical Specification. La validation de profil échoue si un type requis est absent ou non approuvé/frais.

## 6. Versionnement des schémas

- `schemaVersion` identifie une version de schéma de `(artifactType, schemaVersion)` ; une version publiée est immuable.
- Un contenu existant reste validé selon sa `schemaVersion` d'origine ; une nouvelle version de schéma ne réécrit pas les versions existantes.
- Toute évolution incompatible crée une nouvelle `schemaVersion` ; les modalités de compatibilité et de dépréciation sont à trancher (OQ-17).
- Une migration de contenu (upcast) produit une nouvelle version d'artefact, avec provenance et lien `supersedes` si elle remplace l'ancienne.
