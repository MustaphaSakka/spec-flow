# Production SDD Engine — Architecture et contrats (M2)

Conception du bounded context **`Specification Management`** portant le Production SDD Engine. Voir [`ADR-0015`](../adr/0015-format-canonique-json-content-addressable.md) à [`ADR-0019`](../adr/0019-contrats-agents-frontieres-sdd.md), et [`sdd-artifacts.md`](../specifications/sdd-artifacts.md) pour le catalogue. M2 est un **cadrage** : aucun code, migration ou endpoint n'est encore implémenté.

## 1. Responsabilités et frontières

**Le moteur possède** : catalogue/types/profils versionnés, schémas, identité et versions d'artefacts, cycle de vie, canonicalisation et hashes, validation structurelle/dépendances/métier, rapports de validation, graphe de traçabilité et références externes, liaisons d'approbation, propagation d'obsolescence, événements et audit de ses opérations.

**Le moteur ne possède pas** : l'état et les transitions de workflow (`workflow`), l'authentification/décision/expiration/révocation des humains (`human_approval`), les politiques globales de risque (Governance), le code/branches/PR (`code_repository`), les tests/preuves (`quality_review`), l'ingestion GitHub (`github_integration`), l'analyse sémantique LLM (adaptateur externe via port).

```mermaid
flowchart LR
    subgraph Experts["Producteurs / consommateurs"]
        AG["Agents (via Agent Runtime)"]
        HUM["Humains (via future UI/API)"]
        WF["Workflow Orchestration (M3+)"]
    end

    subgraph SDD["Specification Management — Production SDD Engine"]
        APP["Services applicatifs\nCreate/Propose, SubmitForValidation,\nRequestApproval, Traceability queries"]
        DOM["Domaine\nArtifact, ArtifactVersion, ValidationReport,\nTraceLink, ExternalReference, policies"]
        PORTS["Ports sortants :\nContentStore, Repository/UoW, SchemaRegistry,\nRuleSetRegistry, ApprovalGateway, SemanticAnalysis,\nAuditSink, EventPublisher/Outbox, Telemetry"]
    end

    subgraph Ext["Contextes externes"]
        HA["Human Approval"]
        GOV["Governance"]
        QR["Quality & Review"]
        CR["Code Repository"]
        OBJ[("Content store\n(objet adressé par hash)")]
        PG[("PostgreSQL\nschéma specification")]
        LLM["Analyse sémantique\n(consultative)"]
    end

    AG -->|"commandes/requêtes\n(acteur + provenance)"| APP
    HUM -->|"commandes autorisées"| APP
    WF -->|"commandes/lectures"| APP
    APP --> DOM
    APP --> PORTS
    PORTS --> PG
    PORTS --> OBJ
    PORTS -->|"demande/décision liée au hash"| HA
    PORTS -->|"règles/audit/politique"| GOV
    PORTS -->|"références externes\nCodeChange/Test/Evidence"| QR
    PORTS -->|"référence CodeChange"| CR
    PORTS -.->|"contenu délimité\n(non fiable)"| LLM
    SDD -.->|"événements outbox\n(sans modifier WorkflowRun)"| WF
```

## 2. Structure hexagonale cible

```
src/specflow/specification/
  domain/
    canonical.py          # SPEC-CANON-JSON v1, hash
    value_objects.py      # ArtifactId, ArtifactRef, SchemaVersion, ContentHash, ScopeId, ...
    artifact.py           # Artifact, ArtifactVersion, ApprovalBinding, lifecycle
    validation.py         # ValidationReport, ValidationEngine, règles déterministes
    traceability.py       # TraceLink, ExternalReference, TraceabilityService, couverture
    profiles.py           # ArtifactTypeDefinition, ArtifactProfile, ValidationRuleSet
    policies.py           # ProducerAuthorization, ApprovalPolicy, lifecycle policy
    events.py             # événements métier versionnés
  application/
    use_cases/            # commandes et requêtes explicites
    ports/                # inbound + outbound
    contracts/            # DTO et schémas Pydantic v2 aux frontières
  adapters/
    inbound/              # (futur) HTTP/CLI, consommateurs d'événements
    outbound/persistence/ # SQLAlchemy Core, repositories, UnitOfWork, outbox
    outbound/content/     # ContentStorePort (filesystem dev / S3-compatible prod)
    outbound/schemas/     # registre JSON Schema / règles
    outbound/approvals/   # adaptateur Human Approval
    outbound/semantic/    # adaptateur SemanticAnalysisPort (optionnel)
    outbound/audit/       # AuditSink / télémétrie
  bootstrap/              # composition root
```

Règles : `domain/` en Python pur (aucun framework, SQLAlchemy, Pydantic, OpenSpec, LLM) ; `application/` définit les ports et n'importe aucun adaptateur ; les contrats Pydantic vivent aux frontières ; seul le composition root assemble les implémentations.

## 3. Modèle de domaine

### 3.1 Agrégats

| Agrégat racine | Entités / valeurs internes | Invariants clés |
|---|---|---|
| `SpecificationScope` | `ScopeId`, `projectKey`, `changeKey`, `profileVersionRef`, `traceRevision`, `status` | scope unique, profil publié référencé, révision monotone |
| `Artifact` | `ArtifactId`, `scopeId`, `artifactType`, versions (`ArtifactVersion`), `currentApprovedVersion?`, `revision` | identité stable, versions immuables, numéros croissants, `contentHash` unique par artefact, chaîne `supersedes` acyclique, transitions autorisées |
| `ArtifactVersion` (entité) | `ArtifactVersionId`, `versionNumber`, `schemaVersion`, `contentHash`, `contentRef`, `provenance`, `status`, `freshness`, `supersedes?`, `approvalBinding?`, `validationReportId?` | `DRAFT→VALIDATED→APPROVED→SUPERSEDED` uniquement ; version `APPROVED` immuable ; `SUPERSEDED` terminal ; `STALE` dérivé d'un amont remplacé |
| `ApprovalBinding` (entité) | `approvalRef`, `mode` (`HUMAN`/`POLICY_AUTO`), `approverId?`, `decision`, `contentHash`, `schemaVersion`, `decidedAt`, `expiresAt?`, `status` | lié au hash/schema exacts ; une décision humaine expirée/révoquée invalide la liaison ; jamais créé par un agent |
| `ValidationReport` | `ValidationReportId`, `targetRef`, versions schema/ruleSet/profile, `outcome`, `deterministicFindings`, `semanticAdvisory?`, `engineVersion`, `inputHashes`, `createdAt` | immuable ; produit par le moteur ; référence exacte de la cible |
| `ExternalReference` | `ExternalReferenceId`, `scopeId`, `kind` (`CODE_CHANGE`/`TEST`/`EVIDENCE`), `externalId`, `externalVersion`, `contentHash`, `sourceContext`, `createdAt` | clé d'idempotence unique ; aucune copie de contenu métier |
| `TraceLink` | `TraceLinkId`, `scopeId`, `from`, `to`, `relation`, `status` (`ACTIVE`/`RETRACTED`), `createdBy`, `idempotencyKey`, `retractionReason?` | append-only ; pas de suppression physique ; rétractation motivée auditée ; refs dans le même scope ; pas de cycle |
| `ArtifactTypeDefinition`, `ArtifactProfile`, `ValidationRuleSet` | versionnés, immuables après publication | publication réservée aux mainteneurs/opérateurs ; jamais modifiés par un agent ou un contenu d'artefact |

### 3.2 Value objects

`ScopeId`, `ArtifactId`, `ArtifactVersionId`, `ArtifactRef` (`artifactId`, `version`, `contentHash`, `schemaVersion`), `SchemaVersion`, `ContentHash` (`sha256:<64 hex>`), `CanonicalContent`, `Provenance`, `ElementKey`, `TraceNodeRef`, `ExternalRef`, `RuleSetVersion`, `ProfileVersion`, `ApprovalRef`, `Actor` (`AgentActor`/`HumanActor`/`SystemActor`).

### 3.3 Machine de cycle de vie et fraîcheur

```mermaid
stateDiagram-v2
    [*] --> DRAFT: propose version
    DRAFT --> VALIDATED: validations déterministes PASSED\n(et revue sémantique requise complétée)
    DRAFT --> DRAFT: FAILED / NEEDS_REVIEW\n(nouveau rapport, statut inchangé)
    VALIDATED --> APPROVED: mode HUMAN (décision valide liée au hash)\nou mode POLICY_AUTO (décision politique tracée)
    APPROVED --> SUPERSEDED: nouvelle version approuvée
    VALIDATED --> VALIDATED: approbation rejetée\nexpirée/révoquée (reste non approuvée)
    note right of APPROVED
        freshness = FRESH | STALE (dérivé)
        Liaison d'approbation = VALID | EXPIRED | REVOKED | INVALIDATED
        Une version APPROVED dont la liaison est invalide reste dans
        l'historique mais n'est plus utilisable (approval_valid=false).
    end note
```

`freshness` et `approval_valid` sont des états dérivés vérifiés à chaque consommation ; ils ne réécrivent pas l'historique.

### 3.4 Propagation d'obsolescence

```mermaid
sequenceDiagram
    autonumber
    participant Client as Agent / Humain
    participant App as Service applicatif
    participant Art as Artifact (nouvelle version)
    participant Dep as Dépendants (versions liées)
    participant Out as Outbox
    participant Store as PostgreSQL

    Client->>App: ProposeArtifactVersion + SubmitForValidation / Approve
    App->>Art: valider et approuver la nouvelle version
    App->>Store: transaction : nouveau statut APPROVED, ancienne version SUPERSEDED
    App->>Dep: marquer STALE les versions qui référencent l'ancienne (même transaction)
    App->>Out: ArtifactApproved, ArtifactSuperseded, ArtifactBecameStale
    App->>Store: commit atomique
    Note over Dep: Le contenu et l'historique des dépendants restent inchangés ;\nils sont inutilisables pour la conformité jusqu'à une nouvelle version.
```

## 4. Contrats d'utilisation par les agents

### 4.1 Commandes

| Commande | Acteur | Effet | Idempotence |
|---|---|---|---|
| `CreateScope` | opérateur/mainteneur | crée un scope et lie un profil | clé `scopeKey` |
| `CreateArtifact` / `ProposeArtifactVersion` | producteurs autorisés | crée l'artefact ou une nouvelle version `DRAFT`, écrit le contenu dans le content store, enregistre hash/provenance/liens amont | `idempotencyKey` + `expectedVersion` |
| `SubmitForValidation` | producteur autorisé / orchestrateur | exécute les validations configurées, crée `ValidationReport` et promeut `DRAFT→VALIDATED` si `PASSED` | clé `(artifactRef, ruleSetVersion, profileVersion)` |
| `RequestArtifactApproval` | producteur autorisé / orchestrateur | demande à Human Approval une décision sur `(artifactRef, hash)` | clé de demande |
| `RecordExternalReference` | rôles autorisés (ex. Quality/Code/Orchestrator) | enregistre une référence `CODE_CHANGE`/`TEST`/`EVIDENCE` | `(scopeId, kind, externalId, externalVersion, contentHash)` |
| `AddTraceLink` | rôles autorisés | crée un lien typé validé (scope, types, existence, pas de cycle) | `idempotencyKey` |
| `RetractTraceLink` | auteur du lien ou mainteneur | passe le lien `RETRACTED` avec motif (pas de suppression) | commande idempotente |
| `RecordSemanticAnalysis` (interne) | moteur / adaptateur | attache une analyse consultative à un rapport | clé de run |
| Commandes d'administration | mainteneur/opérateur | publient types, profils, jeux de règles (immuables) | clé + version |

Le contenu est fourni au service applicatif comme document JSON (structure validée contre le schéma) ; le moteur ne fait jamais confiance au client pour le hash : il canonicalise et calcule lui-même.

### 4.2 Requêtes

`GetArtifact(artifactId)`, `GetVersion(artifactRef)`, `GetLatestApproved(artifactId)`, `GetValidationReport(id)`, `GetTraceabilityMatrix(scopeId)`, `ListUncoveredRequirements(scopeId)`, `ListStaleArtifacts(scopeId)`, `GetObsolescenceImpact(artifactRef)`, `GetApprovalStatus(artifactRef)`.

### 4.3 Matrice de permissions (par défaut)

| Agent | Produire | Lire | Références externes / liens |
|---|---|---|---|
| Product Agent | `PRD` | artefacts approuvés du scope | non |
| Specification Agent | `FUNCTIONAL_SPECIFICATION`, `TECHNICAL_SPECIFICATION` | oui | non |
| Architecture Agent | `ARCHITECTURE_DOCUMENT` | oui | non |
| Planning Agent | `IMPLEMENTATION_PLAN`, `TASK` | oui | non |
| Coding Agent | non | oui (versions approuvées/fraîches) | `CODE_CHANGE` (via service autorisé) |
| Testing / Quality Agent | non | oui | `TEST`, `EVIDENCE` |
| Review / PR Agent | non | oui | non (lecture seule) |
| Semantic Analyzer | non | contenu fourni par le port uniquement | non |

**Interdits à tout agent** : approuver, révoquer, promouvoir `VALIDATED`/`APPROVED`, modifier schémas/règles/profils/politiques, écrire hors scope, supprimer un lien, contourner le service applicatif.

### 4.4 Provenance et refus

Chaque commande porte `Actor`, `correlationId`, `idempotencyKey`, `expectedVersion`, et pour un agent `agentVersion`, `invocationId`, `promptVersion`, `model`. Toute commande d'un producteur non autorisé, d'un acteur non authentifié ou sans provenance est rejetée (`UnauthorizedProducer`, `MissingProvenance`) et auditée.

## 5. Format canonique, schémas et stockage

Voir ADR-0015. Points clés :
- **JSON canonique `SPEC-CANON-JSON v1`** : UTF-8 sans BOM, NFC, clés triées, pas de doublons, entiers uniquement (plage documentée), pas de NaN/Infinity, séparateurs minimaux, échappements minimaux, bornes de profondeur/taille.
- **Sous-ensemble Markdown restreint** dans les champs texte : pas de HTML brut, pas de balises script/style/iframe, pas de liens exécutables, liste blanche de syntaxe ; rendu séparé de la donnée.
- **Hash** : `sha256:<hex>` sur les octets canoniques du contenu ; `ArtifactRef` inclut `schemaVersion`.
- **Schémas** : JSON Schema 2020-12 versionné par type, immuable ; Pydantic v2 aux frontières avec tests de parité ; bibliothèque de validation JSON Schema.
- **Stockage** : `ContentStorePort` adressé par hash (blob immuable) + métadonnées PostgreSQL. Écriture idempotente avant transaction, vérification d'intégrité à la lecture, GC des orphelins, pièces jointes référencées (type MIME autorisé, taille bornée, hash).

## 6. Validation

```mermaid
flowchart TB
    A["SubmitForValidation(artifactRef)"] --> B["1. Structurelle\nJSON Schema, bornes, Markdown, IDs, refs internes"]
    B --> C["2. Dépendances & profil\nscope, types, amont approuvé/frais, cycles, types requis"]
    C --> D["3. Métier déterministe\nValidationRuleSet versionné"]
    D --> E{"Politique exige\nanalyse sémantique / revue ?"}
    E -- non --> G["Agrégation PASSED/FAILED"]
    E -- oui --> F["4. SemanticAnalysisPort\n(constatifs consultatifs, provenance)"]
    F --> H{"Constat non résolu\nou analyse indisponible ?"}
    H -- oui --> I["NEEDS_REVIEW\nreste DRAFT"]
    H -- non --> G
    G --> J["ValidationReport immuable"]
    I --> J
    J --> K{"PASSED ?"}
    K -- oui --> L["ArtifactVersion: DRAFT → VALIDATED"]
    K -- non --> M["reste DRAFT"]
```

- Les niveaux 1–3 sont strictement déterministes, sans LLM, reproductibles pour des entrées/versions identiques.
- Le niveau 4 est **consultatif** : un constat LLM ne peut jamais, à lui seul, produire `PASSED` ni `APPROVED` ; il peut déclencher `NEEDS_REVIEW` ou exiger une revue humaine selon la politique.
- Toute validation crée un `ValidationReport` immuable ; le dernier rapport déterministe `PASSED` conditionne la promotion.
- Identifiants d'éléments traçables (`REQ-*`, `AC-*`, `DECISION-*`) extraits et validés à l'étape 1.

## 7. Traçabilité

```mermaid
flowchart LR
    REQ["Requirement (REQ-xxx)\nFUNCTIONAL_SPECIFICATION"] -->|SPECIFIES| TS["Technical Specification\n(version)"]
    REQ -->|DERIVES_FROM| PRD["PRD (version)"]
    TS -->|ADDRESSES| DEC["ArchitectureDecision (DECISION-xxx)\nARCHITECTURE_DOCUMENT"]
    REQ -->|ADDRESSES| DEC
    DEC -->|DECOMPOSED_INTO| TASK["Task (TASK-xxx)\nartefact TASK"]
    TS -->|DECOMPOSED_INTO| TASK
    TASK -->|IMPLEMENTED_BY| CC["CodeChange (réf. externe)"]
    REQ -->|VERIFIED_BY| TEST["Test (réf. externe)"]
    TASK -->|VERIFIED_BY| TEST
    TEST -->|EVIDENCED_BY| EV["Evidence (réf. externe)"]
    PLAN["ImplementationPlan"] -->|DECOMPOSED_INTO| TASK
    VNEW["Version N+1"] -->|SUPERSEDES| VOLD["Version N"]
```

- Nœuds internes : `Requirement`, `ArchitectureDecision` (éléments extraits), versions d'artefacts (`FUNCTIONAL_SPECIFICATION`, `TECHNICAL_SPECIFICATION`, `ARCHITECTURE_DOCUMENT`, `IMPLEMENTATION_PLAN`, `TASK`).
- Nœuds externes : `CodeChange`, `Test`, `Evidence` via `ExternalReference` (propriété des contextes externes).
- Identifiants stables : `elementKey` unique par artefact/version, vérifié ; `TraceNodeRef` référence l'`ArtifactRef` exact + `elementKey` éventuel.
- Règles de couverture (configurables par profil) : exigence → spécification technique/décision → tâche → code/test/preuve ; tâche → au moins une exigence ou `chore` justifiée ; liens inter-scopes interdits ; détection des cycles ; rapports déterministes (`GetTraceabilityMatrix`, `ListUncoveredRequirements`).
- Les liens sont append-only ; rétractation motivée auditée (`RETRACTED`), jamais de suppression ; une correction s'exprime par un nouveau lien.

## 8. Approbation et frontière Human Approval / Workflow

```mermaid
sequenceDiagram
    autonumber
    participant Actor as Agent/Humain
    participant SDD as SDD Engine
    participant HA as Human Approval
    participant WF as Workflow (M3+)
    participant Out as Outbox

    Actor->>SDD: RequestArtifactApproval(artifactRef, hash, policy)
    SDD->>HA: créer/ouvrir demande liée à artifactRef + hash
    HA-->>Actor: demande présentée (contexte, hash, échéance)
    Actor->>HA: décision humaine (approve/reject)
    HA->>SDD: décision (approvalRef, hash, approver, décision, date) — événement/port
    SDD->>SDD: vérifier hash exact, expiration, non-révocation, autorisation
    alt décision valide
        SDD->>Out: ApprovalBinding enregistrée + ArtifactApproved
    else décision invalide/expirée/révoquée
        SDD->>Out: refus / ApprovalBindingInvalidated
    end
    SDD-->>WF: événements outbox (ArtifactApproved)
    Note over WF: WF décide de sa propre transition ; le moteur ne touche jamais WorkflowRun
```

- Le moteur ne stocke ni mot de passe, ni jeton, ni identité authentifiée : il fait confiance à la décision signée/contractuelle de Human Approval et vérifie le hash.
- Expiration/révocation : liaison `EXPIRED`/`REVOKED`/`INVALIDATED`, version non utilisable (`approval_valid=false`), événement émis ; pas de réécriture d'historique.
- Mode `POLICY_AUTO` : uniquement pour les types/profils l'autorisant ; une `PolicyDecision` tracée est enregistrée, jamais un LLM.

## 9. Persistance PostgreSQL et transactionnalité

Schéma `specification` (propriétaire : module) :

| Table logique | Contenu clé |
|---|---|
| `scopes` | `id`, `project_key`, `change_key` (unique), `profile_version`, `status`, `trace_revision` |
| `artifact_type_definitions` | `artifact_type`, `schema_version`, schéma JSON, politique, version, publié le |
| `artifact_profiles` | `profile_key`, `version`, required/optional types, liens requis, overrides |
| `validation_rule_sets` | `rule_set_key`, `version`, règles, publié le |
| `artifacts` | `id`, `scope_id`, `artifact_type`, `current_approved_version_id?`, `revision`, timestamps |
| `artifact_versions` | `id`, `artifact_id`, `version_number`, `schema_version`, `content_hash`, `content_ref`, `provenance`, `status`, `supersedes_version_id?`, `stale_reason?`, `stale_since?`, `created_at`, `validated_at?`, `approved_at?`, `superseded_at?` |
| `approval_bindings` | `id`, `artifact_version_id`, `mode`, `approval_ref`, `approver_id?`, `decision`, `content_hash`, `schema_version`, `decided_at`, `expires_at?`, `status`, `invalidated_at?`, `reason?` |
| `validation_reports` | `id`, `artifact_version_id`, `schema_version`, `rule_set_version`, `profile_version`, `outcome`, `deterministic_findings` JSONB, `semantic_advisory` JSONB?, `engine_version`, `input_hashes`, `created_at` |
| `external_references` | `id`, `scope_id`, `kind`, `external_id`, `external_version`, `content_hash`, `source_context`, `created_at`, unique scope/kind/external_id/version |
| `trace_elements` | `id`, `artifact_version_id`, `element_kind`, `element_key`, `content_hash` |
| `trace_links` | `id`, `scope_id`, `from_node`, `to_node`, `relation`, `status`, `idempotency_key`, `created_by`, `created_at`, `retracted_at?`, `retraction_reason?` |
| `sdd_commands` | `idempotency_key` unique, `command_type`, `actor`, `payload_hash`, `result`, `created_at` |
| `sdd_events` | append-only (id, aggregate, type, schema_version, payload, occurred_at, correlation_id) |
| `outbox_events` | publication au moins une fois, même modèle que M0/M1 |

Contraintes : `UNIQUE(artifact_id, version_number)`, `UNIQUE(artifact_id, content_hash)`, unicité des clés d'idempotence, index sur `(scope_id, artifact_type)` et `(scope_id, status)`, `trace_elements(artifact_version_id, element_kind, element_key)` unique. Toutes les mutations d'un artefact (version/statut/liaison/validation/lien/outbox) se font dans une transaction ; le contenu du content store est écrit avant puis référencé (GC des orphelins).

## 10. Sécurité, audit et observabilité

- **Contenu non fiable** : JSON Schema strict, bornes, Markdown restreint sans HTML/script, pas d'exécution de contenu, pas de modification de règles/politiques par contenu, analyse sémantique délimitée.
- **Contrôle d'accès** : matrice producteurs/rôles appliquée dans l'application ; agents sans approbation/validation ; humains authentifiés par Human Approval ; fail-closed.
- **Audit** : `AuditSink`/outbox pour création, version, validation, approbation, liaison, lien/rétractation, référence externe, obsolescence ; acteur, corrélation, idempotence, hashes avant/après, versions de schéma/règles/politique. Intégration future au journal chaîné Governance.
- **Observabilité** : traces par commande (`scope_id`, `artifact_id`, `artifact_version_id`, `command_id`), métriques de validation/échecs/obsolescence, logs expurgés (pas de contenu intégral d'artefact).
- **Erreurs typées** : `NotFound`, `VersionConflict`, `InvalidTransition`, `ValidationFailed`, `NeedsReview`, `UnauthorizedProducer`, `MissingProvenance`, `StaleArtifact`, `ArtifactNotUsable`, `ContentIntegrityError`, `ApprovalMismatch`, `InvalidTraceLink`, `RuleSetUnavailable`.

## 11. Stratégie de tests (attendus d'implémentation)

| Niveau | Cible | Exemples |
|---|---|---|
| Domaine & canonicalisation | `SPEC-CANON-JSON`, hash, VOs, agrégats, lifecycle | propriétés de canonicalisation (Unicode NFC, ordre des clés, doublons rejetés, entiers, profondeur), chaîne de versions, transitions autorisées/interdites, invariants |
| Validation déterministe | schémas, dépendances, règles métier | payloads valides/invalides par type, IDs dupliqués, refs manquantes/inter-scopes, cycles, version de règles |
| Analyse sémantique | port + advisory | constat LLM non bloquant seul, `NEEDS_REVIEW`, indisponibilité, provenance sans secret |
| Traçabilité | extraction, liens, couverture | `REQ/AC/DECISION` stables, doublons, tâches orphelines, `chore`, couverture, cycles, rétractation, références externes idempotentes |
| Approbations | liaison hash/expiration/révocation | décision mauvais hash refusée, agent interdit, expiration/révocation → invalidation, réapprobation après nouvelle version, aucun effet Workflow |
| Contrats agents | commandes/requêtes + permissions | producteurs autorisés/interdits, provenance obligatoire, absence d'écriture directe, idempotence, conflit `expectedVersion` |
| Persistance PostgreSQL | Testcontainers | upgrade/downgrade/upgrade, contraintes uniques, ON CONFLICT, atomicité version+validation+outbox, rollback, concurrence de deux révisions, content store + intégrité + GC |
| Architecture & sécurité | import-linter/AST + fixtures hostiles | domaine sans frameworks/OpenSpec/LLM, application sans adaptateurs, injection dans contenu, HTML/script, tailles/déprofondeurs, logs expurgés |
| Non-régression LLM/golden | artefacts générés | fixtures valides/invalides/ambiguës, validations déterministes indépendantes du LLM, stabilité des schémas |

## 12. Ce qui n'est pas décidé ici

OQ-17 (compatibilité et évolution des schémas / Markdown exact), OQ-18 (fournisseur et contrat d'analyse sémantique), OQ-19 (profondeur exacte de couverture et rétractation), OQ-20 (administration des schémas/profils/règles). Prérequis d'implémentation : OQ-03 stockage objet, OQ-04 identité des approbateurs, OQ-05 seuils/approbations, OQ-06 rétention.

## 13. Implémentation M2 et traçabilité des tests

> **Intégration M3** : l'expiration post-approbation d'une liaison est prévue via l'extension additive `ExpireApprovalBinding` (ADR-0024, **acceptée** comme exception autorisée à la non-modification fonctionnelle de M2) qui utilise l'invalidation `EXPIRED` déjà supportée par le domaine ; les commandes existantes (`RequestArtifactApproval`, `ApplyApprovalDecision`, `RevokeApproval`) restent inchangées. Le pont M3 résout `artifact_version_id` via `GetArtifact` ; aucune dépendance de domaine M3 n'est introduite dans M2.

Implémentation dans `src/specflow/specification/` (domaine pur, application, adaptateurs, bootstrap), migration Alembic `0002_m2_specification_engine` (schéma `specification`). Choix d'implémentation minimaux assumés, sans trancher les OQ :

- Hash : domaine de séparation `specflow:sdd:v1:<artifactType>:<schemaVersion>\n` + octets canoniques (conforme à la décision M2, précisé dans ADR-0015).
- `ContentStorePort` : adaptateur système de fichiers adressé par hash pour dev/test ; l'adaptateur S3/objet reste à brancher (OQ-03).
- `ApprovalGateway` : port + adaptateur en mémoire pour tests ; `Human Approval` n'est pas implémenté (périmètre M3+).
- `SemanticAnalysisPort` : port optionnel sans fournisseur LLM branché (OQ-18).
- Schémas et profils intégrés v1 ; l'administration (OQ-20) et la politique d'évolution (OQ-17) restent ouvertes.
- Les `ValidationReport` sont persistés dans `validation_reports`/`validation_findings` ; le type d'artefact `VALIDATION_REPORT` est catalogué pour l'avenir.

| Exigence M2 | Tests principaux |
|---|---|
| Catalogue et profils | `tests/unit/specification/domain/test_catalog_and_contracts.py`, `test_engine_additional.py::test_optional_artifact_types_may_be_absent...`, `test_unknown_schema_version_and_not_applicable_approval` |
| Identité stable et versions immuables | `test_domain_artifacts.py::test_artifact_versions_are_immutable...`, `test_engine_core.py::test_propose_version_lifecycle...` |
| Format canonique et hash | `test_canonicalization.py` (tous), `test_domain_artifacts.py::test_hash_is_deterministic_and_domain_separated` |
| Cycle de vie contrôlé | `test_domain_artifacts.py::test_lifecycle_transitions...`, `test_new_approved_version...`, `test_engine_core.py::test_structural_business...` |
| Modes d'approbation | `test_engine_core.py::test_human_approval...`, `test_policy_auto_approval...`, `test_engine_additional.py::test_unknown_schema_version_and_not_applicable_approval` |
| Approbation liée au hash | `test_engine_core.py::test_human_approval...` (hash mismatch, expiration, révocation), `test_approval_binding_validity...` |
| Invalidation / réapprobation | `test_engine_core.py::test_human_approval...`, `test_artifact_approval_invalidation...` |
| Validation structurelle | `test_engine_core.py::test_structural_business_and_report_immutability`, `test_domain_artifacts.py::test_business_rules_are_deterministic` |
| Dépendances et profil | `test_engine_core.py::test_dependency_profile_validation...`, `test_cross_scope_dependency_and_dependency_cycle...`, `test_engine_additional.py::test_optional_artifact_types...` |
| Validation métier versionnée | `test_engine_additional.py::test_versioned_rule_set_changes_validation_outcome`, `test_domain_artifacts.py::test_business_rules_are_deterministic` |
| Analyse sémantique consultative | `test_engine_core.py::test_semantic_analysis_is_consultative_only` |
| Rapport de validation immuable | `test_domain_artifacts.py::test_semantic_advisory_models...`, `test_engine_core.py::test_structural_business...`, `test_postgres_specification_engine.py::test_full_engine_flow...` |
| Graphe de traçabilité / identifiants | `test_domain_artifacts.py::test_trace_elements_extraction...`, `test_engine_traceability.py` |
| Couverture / tâches orphelines | `test_domain_artifacts.py::test_coverage_computation...`, `test_engine_traceability.py::test_traceability_matrix...`, `test_engine_additional.py::test_task_orphan_rule...` |
| Références externes | `test_engine_core.py::test_queries_external_reference...`, `test_engine_traceability.py` |
| Propagation d'obsolescence | `test_domain_artifacts.py::test_staleness_is_derived...`, `test_engine_core.py::test_policy_auto_approval_and_supersession...`, `test_postgres_specification_engine.py::test_supersession_and_staleness_propagation...` |
| Contrats agents | `test_engine_core.py::test_propose_version_lifecycle...`, `test_propose_rejects_unauthorized...`, `test_engine_traceability.py::test_traceability_matrix...` |
| Permissions par rôle | `test_engine_core.py::test_create_scope_permissions...`, `test_propose_rejects_unauthorized_producer...`, `test_queries_external_reference...`, `test_human_approval...` |
| Idempotence / concurrence | `test_engine_core.py::test_propose_version_lifecycle...`, `test_postgres_specification_engine.py::test_optimistic_concurrency...`, `test_full_engine_flow...` |
| Transactionnalité et outbox | `test_engine_core.py::test_outbox_failure...`, `test_postgres_specification_engine.py::test_transaction_rollback_and_orphan_content_gc`, `test_full_engine_flow...` |
| Événements versionnés | `test_full_engine_flow...`, `test_policy_auto_approval...`, `test_engine_traceability.py` |
| Frontière Human Approval / Workflow | `test_engine_core.py::test_human_approval...`, `tests/architecture/test_specification_boundaries.py` |
| Contenus non fiables / injections | `test_engine_core.py::test_structural_business...` (HTML), `test_engine_additional.py::test_prompt_injection_text_is_data...` |
| Audit append-only | `test_engine_core.py::test_propose_version_lifecycle...`, `test_postgres_specification_engine.py::test_full_engine_flow...` (chaîne + altération) |
| Stockage de contenu et intégrité | `test_engine_core.py::test_validation_detects_content_integrity_failure`, `test_postgres_specification_engine.py::test_content_store_integrity_and_corruption_failure`, `test_engine_additional.py::test_filesystem_content_store_behaviour` |
| Indépendance OpenSpec | `tests/architecture/test_specification_boundaries.py`, `import-linter` (8 contrats) |

## MVP-3 — requête additive de contenu d'artefact

`SpecificationEngine.get_artifact_content(artifact_id, version_number)` expose en lecture vérifiée le contenu canonique d'une version (contrôle de hash via le stockage adressé par hash), sans modifier les contrats ou schémas M2 existants. L'adaptateur `SpecificationEngineSddPort` l'expose à `workflow` via `SddPort.get_artifact_content` pour fournir aux agents cognitifs les contenus d'artefacts nécessaires (PRD, spécification fonctionnelle, architecture, spécification technique, plan).
