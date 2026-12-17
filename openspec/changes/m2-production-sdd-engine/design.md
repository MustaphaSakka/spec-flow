# Design — M2 : Production SDD Engine

## Context

Voir `proposal.md` et `specs/specification-management/spec.md`. M0 a défini la chaîne SDD de haut niveau et les frontières des bounded contexts ; M1 fournit l'ingestion GitHub et `WorkflowRequested.v1`. M2 conçoit le moteur qui portera la source de vérité documentaire pour les futurs agents : il raffine le bounded context `Specification Management` sans modifier le comportement M0/M1 ni implémenter de code.

Documents détaillés associés : `docs/specifications/sdd-artifacts.md` (catalogue et schémas par type), `docs/architecture/sdd-engine.md` (architecture, ports, diagrammes, contrats, persistance), ADR-0015 à ADR-0019.

## Goals / Non-Goals

**Goals:**
- Modèle canonique d'artefacts SDD indépendant d'OpenSpec et des fournisseurs LLM.
- Cycle de vie déterministe, versions immuables, hashes vérifiables et propagation d'obsolescence.
- Validation à quatre niveaux clairement séparés : structurelle, dépendances/profil, métier déterministe, sémantique consultative.
- Graphe de traçabilité typé et vérifiable : exigence → spécification → décision d'architecture → tâche → changement de code → test → preuve.
- Approbations d'artefacts liées au hash, déléguées à Human Approval, distinctes des transitions de workflow.
- Contrats d'utilisation par les agents avec provenance, permissions, idempotence et concurrence optimiste.
- Persistance PostgreSQL transactionnelle avec outbox, contenu adressé par hash, audit append-only.
- Défense en profondeur contre les contenus non fiables et les injections de prompt.

**Non-Goals:**
- Implémenter le moteur, créer des migrations, endpoints, agents, LLM ou orchestrateur (M2 = cadrage uniquement).
- Remplacer OpenSpec ou imposer un format OpenSpec au moteur.
- Modéliser l'exécution des agents, l'appel LLM, le sandbox, la création de PR ou les tests de code généré.
- Définir l'UI d'approbation ou l'authentification des humains (Human Approval / OQ-04).
- Modéliser le workflow et ses transitions ; le moteur ne fait qu'exposer des événements et des services.

## Decisions

### D1 — Bounded context `Specification Management` (Production SDD Engine)
Le moteur est un module hexagonal dédié (`specification` dans l'arborescence cible, schéma PostgreSQL `specification`), distinct de `workflow`, `agent_execution`, `human_approval`, `code_repository`, `quality_review`, `github_integration` et `governance`.

- `domain/` : agrégats, value objects, services domaine, règles de canonicalisation, machines de statut et invariants — Python pur, sans FastAPI/Pydantic/SQLAlchemy/OpenSpec/LLM.
- `application/` : services applicatifs explicites (commandes/requêtes), ports entrants/sortants, DTO et contrats Pydantic v2 aux frontières.
- `adapters/` : persistance PostgreSQL (SQLAlchemy 2.0 Core + psycopg 3), stockage de contenus (`ContentStorePort`), registre de schémas/règles, analyse sémantique optionnelle (port), audit/outbox, observabilité.
- `bootstrap/` : composition root.

Frontières : le moteur **possède** le catalogue, les schémas, les artefacts/versions, la validation déterministe, les rapports de validation, la traçabilité et les liaisons d'approbation. Il **ne possède pas** les demandes/décisions humaines (`human_approval`), l'état du workflow (`workflow`), le code/les tests/les preuves (`code_repository`/`quality_review`), les politiques de risque globales (`governance`).

### D2 — Catalogue d'artefacts et profils versionnés
Sept types canoniques sont définis : `PRD`, `FUNCTIONAL_SPECIFICATION`, `TECHNICAL_SPECIFICATION`, `ARCHITECTURE_DOCUMENT`, `IMPLEMENTATION_PLAN`, `TASK`, `VALIDATION_REPORT`. La correspondance avec M0 est : `Specification` M0 → `FUNCTIONAL_SPECIFICATION` + `TECHNICAL_SPECIFICATION` ; `Issue`, `CodeChange`, `TestEvidence`, `ReviewReport`, `PullRequest` restent détenus par leurs contextes et sont **référencés** (`ExternalReference`), pas copiés.

Chaque type possède une `ArtifactTypeDefinition` versionnée et immuable : rôle, schéma JSON Schema 2020-12, contraintes, producteurs autorisés, dépendances amont typées (requises/optionnelles), mode d'approbation par défaut (`HUMAN`, `POLICY_AUTO`, `NOT_APPLICABLE`), règles fixes d'extraction d'éléments traçables (requirements, acceptance criteria, architecture decisions) et règles de bornes (tailles, profondeur).

Un `ArtifactProfile` versionné, associé à un `SpecificationScope`, déclare les types requis et optionnels, les liens requis, les règles de couverture et les surcharges de mode d'approbation. **Aucun type n'est globalement obligatoire** : un profil peut omettre PRD ou Architecture Document. La conformité d'un scope est évaluée contre le profil référencé.

Détail par type : `docs/specifications/sdd-artifacts.md`.

### D3 — Format canonique, schémas et stockage de contenus
- **Format canonique de persistance et de hash : JSON canonique SpecFlow (`SPEC-CANON-JSON v1`)** : UTF-8 sans BOM, chaînes normalisées NFC, clés d'objet triées par point de code, séparateurs sans espaces superflus, échappements minimaux, nombres limités aux entiers signés dans une plage documentée (pas de flottants, NaN, Infinity), rejet des clés dupliquées, profondeur et tailles bornées. Les textes riches (descriptions, scénarios, justifications) sont des champs chaîne contenant un **sous-ensemble Markdown restreint** (pas de HTML brut, pas de script, pas d'URL exécutable) ; Markdown est un format de présentation/lecture, jamais le format canonique. YAML est écarté comme format canonique (commentaires, ambiguïtés de typage, canonicalisation fragile).
- **Schémas** : JSON Schema 2020-12 versionné par `(artifactType, schemaVersion)` est la référence portable ; des modèles Pydantic v2 miroitent les contrats de commande/requête et sont vérifiés par tests de parité avec les schémas. Les versions de schéma publiées sont immuables ; une évolution incompatible crée une nouvelle `schemaVersion`, sans réécrire les versions existantes.
- **Empreinte** : `contentHash = "sha256:" + SHA-256(bytes canoniques du contenu)`. Un `ArtifactRef` étendu inclut `{artifactId, version, contentHash, schemaVersion}` ; l'approbation, la validation et les liens référencent cette référence exacte.
- **Stockage** (conforme ADR-0005) : métadonnées et graphe dans PostgreSQL ; contenus immuables écrits via `ContentStorePort` dans un magasin adressé par hash (`sha256/<hex>`). Les pièces jointes sont des références externes au même magasin avec type MIME autorisé, taille bornée et hash ; le JSON canonique reste la source de vérité sémantique. Écriture idempotente du blob avant la transaction, vérification d'intégrité à la lecture, GC des blobs orphelins par processus séparé idempotent.

### D4 — Modèle de domaine et agrégats
- **`SpecificationScope`** (racine) : `scopeId`, `projectKey`, `changeKey`, `profileVersionRef`, `status` (`ACTIVE`, `CLOSED`), `traceRevision`. Frontière de cohérence logique pour profils et traçabilité.
- **`Artifact`** (racine) : `artifactId` stable, `scopeId`, `artifactType`, versions (`ArtifactVersion` entités immuables), version approuvée courante, révision optimiste. Porte le cycle de vie et les invariants d'identité/version.
- **`ArtifactVersion`** (entité dans l'agrégat `Artifact`) : `versionNumber`, `schemaVersion`, `contentHash`, `contentRef`, `provenance`, `status` (`DRAFT`, `VALIDATED`, `APPROVED`, `SUPERSEDED`), `supersedesVersionId?`, `freshness` (`FRESH`, `STALE` + motif/référence amont), `approvalBinding?`, `latestValidationReportId?`, horodatages et version optimiste.
- **`ApprovalBinding`** (entité dans `ArtifactVersion`) : liaison vers une décision de `Human Approval` ou une décision de politique `POLICY_AUTO` : `approvalRef`, `approverId?`, `decision`, `contentHash`, `schemaVersion`, `decidedAt`, `expiresAt?`, `status` (`VALID`, `EXPIRED`, `REVOKED`, `INVALIDATED`), motif.
- **`ValidationReport`** (racine, immuable) : cible `ArtifactRef`, versions de schéma/règles/profil, `validationRunId`, résultat (`PASSED`, `FAILED`, `NEEDS_REVIEW`), constats déterministes, section consultative sémantique (provenance modèle/prompt), `engineVersion`, horodatage.
- **`ExternalReference`** (racine) : `scopeId`, `kind` (`CODE_CHANGE`, `TEST`, `EVIDENCE`), `externalId`, `externalVersion`, `contentHash`, `sourceContext`, métadonnées bornées ; propriétaire externe, le moteur ne détient que la référence.
- **`TraceLink`** (racine) : `scopeId`, nœud source/cible typés, `relation`, acteur, horodatage, statut (`ACTIVE`, `RETRACTED`), clé d'idempotence ; liens append-only (correction par rétractation motivée auditée, pas de suppression).
- **Configurations versionnées** : `ArtifactTypeDefinition`, `ArtifactProfile`, `ValidationRuleSet` (immutables dès publication ; cycle `DRAFT → PUBLISHED → SUPERSEDED` géré par opérateur/mainteneur, hors agents).
- **Services domaine** : `Canonicalizer`, `ContentHashCalculator`, `LifecyclePolicy`, `ValidationEngine` (règles déterministes), `TraceabilityService` (couverture, cycles, scope), `ObsolescencePolicy`, `ProducerAuthorizationPolicy`.
- **Événements** : `ArtifactVersionCreated`, `ValidationCompleted`, `ArtifactValidated`, `ArtifactApproved`, `ArtifactSuperseded`, `ArtifactBecameStale`, `ApprovalBindingInvalidated`, `ExternalReferenceLinked` (tous versionnés dans l'outbox).

### D5 — Cycle de vie, immuabilité et propagation d'obsolescence
États canoniques : `DRAFT → VALIDATED → APPROVED → SUPERSEDED`. Précisions qui raffinent M0 sans le contredire :
- Une validation structurelle/dépendances/métier échouée laisse la version en `DRAFT` (le rapport `ValidationReport` porte `FAILED`) ; `NEEDS_REVIEW` laisse en `DRAFT` tant que la revue exigée n'est pas complétée. `PENDING_APPROVAL` et `REJECTED` ne sont **pas** des états du cycle de vie de l'artefact : ce sont des états de demande/décision dans `Human Approval` ; un rejet laisse la version `VALIDATED` non approuvée.
- `VALIDATED → APPROVED` suit le mode d'approbation du type/profil : `HUMAN` (liaison à une décision humaine valide et non expirée/non révoquée sur le hash exact), `POLICY_AUTO` (décision de politique tracée), `NOT_APPLICABLE` (reste `VALIDATED`, cas du `ValidationReport`).
- Une version n'est jamais modifiée : toute révision crée une nouvelle version avec `supersedes` vers la version précédente. Une approbation n'est valable que pour le hash qu'elle référence.
- Une nouvelle version brouillon ne rétrograde pas la version approuvée précédente. Ce n'est que lorsque la nouvelle version devient `APPROVED` que l'ancienne passe atomiquement à `SUPERSEDED` et que les dépendants sont propagés.
- **Obsolescence** : chaque version porte une fraîcheur dérivée (`FRESH`/`STALE`) distincte de son statut historique. Quand une version amont passe `SUPERSEDED`, toutes les versions dépendantes qui la référencent sont marquées `STALE` (sans réécrire leur contenu ni effacer leur statut/historique), émettent `ArtifactBecameStale` et ne sont plus considérées conformes pour la production/la consommation réglementée. Pour redevenir fraîche, le dépendant publie une nouvelle version référençant l'amont courant, qui doit être revalidée/réapprouvée.
- **Expiration/révocation** : la liaison d'approbation passe `EXPIRED`/`REVOKED`/`INVALIDATED`, la version reste `APPROVED` dans son historique mais n'est plus **utilisable** (`approval_valid=false`) ; `ApprovalBindingInvalidated` est émis et toute consommation vérifie la validité de la liaison.
- La chaîne `supersedes` est acyclique et ordonnée ; une version `SUPERSEDED` est terminale.

### D6 — Validation à quatre niveaux
1. **Structurelle (déterministe)** : JSON Schema 2020-12 du type/version, bornes, sous-ensemble Markdown, unicité et format des identifiants internes, références internes, éléments traçables extractibles.
2. **Dépendances et profil (déterministe)** : refs résolues dans le même scope, types/versions attendus, amont requis approuvé/frais, absence de cycle, types requis du profil présents.
3. **Métier (déterministe)** : jeux de règles versionnés et immuables (`ValidationRuleSet`) : règles du dépôt/projet, complétude, couverture minimale, contraintes de politique ; résultat reproductible et référencé par version de règles. Aucun LLM n'intervient dans ces trois niveaux.
4. **Sémantique (consultative)** : via port `SemanticAnalysisPort`, le moteur peut demander une analyse (ambiguïtés, contradictions, cohérence) à un futur adaptateur LLM. Les constats sont stockés comme **advisories** avec provenance (modèle, version de prompt, hash d'entrées) et ne peuvent jamais, à eux seuls, faire passer une version à `VALIDATED` ou `APPROVED`. Si la politique exige une analyse sémantique ou une revue humaine pour ce type/profil, l'absence ou un constat non traité produit `NEEDS_REVIEW` et bloque la promotion. Un humain peut résoudre par revue tracée ; un LLM ne décide jamais de la conformité finale.

Chaque exécution crée un `ValidationReport` immuable ; les validations sont dédupliquées/idempotentes par `(artifactRef, schemaVersion, ruleSetVersion, profileVersion, validationRunId)`. Toute modification de contenu, d'amont ou de version de règles rend la validation antérieure non applicable (réévaluation requise).

### D7 — Traçabilité typée et couverture
Nœuds du graphe :
- **Éléments internes** extraits déterministiquement des versions : `Requirement` (`REQ-*`, avec critères d'acceptation `AC-*`) dans `FUNCTIONAL_SPECIFICATION`, `ArchitectureDecision` (`DECISION-*`) dans `ARCHITECTURE_DOCUMENT`.
- **Artefacts** : versions de `FUNCTIONAL_SPECIFICATION`, `TECHNICAL_SPECIFICATION`, `ARCHITECTURE_DOCUMENT`, `IMPLEMENTATION_PLAN`, `TASK`.
- **Références externes** : `CODE_CHANGE`, `TEST`, `EVIDENCE` (propriétés d'autres contextes, référencées).

Relations typées : `DERIVES_FROM`, `SPECIFIES`, `IMPLEMENTS`, `ADDRESSES` (décision d'architecture ↔ exigence/spécification), `DECOMPOSED_INTO` (spécification/décision → tâche), `IMPLEMENTED_BY` (tâche → code change), `VERIFIED_BY` (exigence/tâche → test), `EVIDENCED_BY` (test → preuve), `SUPERSEDES`. La chaîne canonique cible est `Requirement → Specification → ArchitectureDecision → Task → CodeChange → Test → Evidence`, chaque maillon étant vérifié dans le même scope.

Règles de couverture déterministes :
- toute exigence d'une version de spécification approuvée est reliée à au moins une spécification technique/architecture décision et à au moins une tâche, puis in fine à un code change, un test et une preuve (profondeur exacte dépendante du profil) ;
- toute tâche est liée à au moins une exigence, sauf tâche `chore` marquée avec justification acceptée par règle ;
- toute référence externe est valide (existe, hash/version cohérents) et dans le même scope ;
- détection des cycles et des liens orphelins ;
- la matrice de couverture et les rapports d'écarts sont calculés par requêtes/services déterministes, sans LLM.

Identifiants : `ArtifactId` et `ArtifactVersionId` UUID stables ; `elementKey` (ex. `REQ-001`, `AC-001-1`, `DECISION-001`) unique dans l'artefact, vérifié à la validation ; une clé réutilisée avec un contenu sémantique différent est signalée (règle de stabilité). Les liens référencent la version exacte (`ArtifactRef` + `elementKey`).

### D8 — Approbation et frontière avec Human Approval et Workflow
- `Human Approval` possède les demandes (`ApprovalRequest`), l'authentification et l'autorisation des humains, les décisions (`ApprovalDecision`), l'expiration et la révocation. Le moteur expose `RequestArtifactApproval` (idempotent) et consomme des décisions/événements (`ApprovalGranted`, `ApprovalRejected`, `ApprovalExpired`, `ApprovalRevoked`) via un port/adaptateur.
- Le moteur n'accepte une décision que si : `approvalId` connu, décision positive, hash et `schemaVersion` exacts de la version ciblée, décision non expirée/non révoquée, approbateur humain autorisé (vérifié par Human Approval), règle de politique applicable respectée (ex. `four-eyes`).
- Il enregistre une `ApprovalBinding` immuable (historique) et ne stocke jamais de secret ni de jeton ; il ne décide pas lui-même qui est humain.
- **Séparation stricte** : approuver un artefact ouvre `ArtifactApproved` ; la transition de workflow associée (ex. SPECIFYING → ARCHITECTING) appartient exclusivement à l'orchestrateur. Le moteur ne lit ni ne modifie `WorkflowRun`.
- Révocation/expiration : mise à jour de la liaison, émission `ApprovalBindingInvalidated`, vérification systématique de validité avant toute consommation ; les données historiques restent lisibles.

### D9 — Contrats d'utilisation par les agents et permissions
Les agents ne modifient jamais les artefacts persistés directement (pas d'accès DB/objet store) ; ils passent par des services applicatifs explicites, avec acteur (`AgentActor` : rôle, agentVersion, invocationId, promptVersion, model) ou `HumanActor`, `correlationId`, `idempotencyKey`, `expectedVersion` et provenance.

Commandes principales :
- `CreateArtifact` / `ProposeArtifactVersion` (type, scope, schemaVersion, contenu canonique, provenance, `supersedes?`, liens amont déclarés) ;
- `SubmitForValidation` (déclenche validation structurelle/dépendances/métier et, si configuré, analyse sémantique consultative) ;
- `RequestArtifactApproval` (délègue à Human Approval) ;
- `RecordExternalReference` et `AddTraceLink` / `RetractTraceLink` (rôles autorisés) ;
- Queries : `GetArtifact`, `GetVersion`, `GetLatestApproved`, `GetValidationReport`, `GetTraceabilityMatrix`, `ListUncoveredRequirements`, `ListStaleArtifacts`, `GetObsolescenceImpact`.

Matrice de production par défaut (surchargeable uniquement par version de `ArtifactTypeDefinition`, jamais par le contenu d'un artefact) :

| Rôle agent | Types produits | Droits |
|---|---|---|
| Product Agent | `PRD` | créer/proposer, lire, demander validation/approbation |
| Specification Agent | `FUNCTIONAL_SPECIFICATION`, `TECHNICAL_SPECIFICATION` | créer/proposer, lire |
| Architecture Agent | `ARCHITECTURE_DOCUMENT` | créer/proposer, lire |
| Planning Agent | `IMPLEMENTATION_PLAN`, `TASK` | créer/proposer, lire |
| Coding / Testing / Quality / Review / PR Agents | aucun artefact SDD du moteur | lire versions approuvées/fraîches ; enregistrer références externes `CODE_CHANGE`/`TEST`/`EVIDENCE` via le service autorisé |
| Semantic Analyzer | aucun artefact ; produire une analyse consultative via port | aucun droit d'écriture d'artefact |
| Humain (Product/Architecture/Planning/… selon politique) | types autorisés par politique | créer/proposer ; décisions d'approbation via Human Approval |

Interdits absolus pour tout agent : approuver, révoquer, promouvoir `VALIDATED`/`APPROVED`, modifier schémas/règles/profils/politiques, rétracter un lien d'un autre acteur, écrire hors scope.

### D10 — Persistance, transactions, idempotence et concurrence
Schéma PostgreSQL `specification` (propriété exclusive du module) : `scopes`, `artifact_type_definitions`, `artifact_profiles`, `validation_rule_sets`, `artifacts`, `artifact_versions`, `approval_bindings`, `validation_reports`, `validation_findings`, `external_references`, `trace_links`, `trace_elements`, `sdd_commands` (idempotence), `sdd_events` (append-only), `outbox_events`.

- **Transactions** : une commande = une transaction PostgreSQL ; version/statut/lien/rapport/liaison d'approbation/outbox/audit-sink-event écrits atomiquement. Contenu écrit dans le content store avant la transaction (idempotent par hash) ; échec DB → rollback et blob orphelin nettoyé ultérieurement.
- **Idempotence** : clé unique par commande (`sdd_commands`), résultat enregistré retourné sur doublon ; `UniqueConstraint(artifact_id, version_number)`, `UniqueConstraint(artifact_id, content_hash)`, unicité des liens et références externes ; insertion `ON CONFLICT` maîtrisée.
- **Concurrence** : version attendue obligatoire pour toute mutation d'artefact (`expectedVersion`), mise à jour conditionnelle/verrou optimiste ; conflit → `409` applicatif sans écrasement. Pour les liens/scope, révision de scope (`traceRevision`) ou contraintes uniques + détection de cycle dans la transaction.
- **Observabilité/erreurs** : événements versionnés dans l'outbox (pas de broker en v0, cf. ADR-0003) ; consommateurs idempotents ; erreurs typées (`ValidationFailed`, `VersionConflict`, `ArtifactNotUsable`, `StaleArtifact`, `UnauthorizedProducer`, `ContentIntegrityError`).
- **Audit** : port `AuditSink` alimenté dans la transaction via outbox/événements ; toute opération sensible produit une entrée append-only avec acteur, corrélation, idempotence, hash avant/après, versions de schéma/règles/politique ; intégration future avec le journal chaîné `governance`.
- **Stockage** : contenus et pièces jointes via `ContentStorePort` (hash, taille, type MIME) ; aucune donnée binaire dans PostgreSQL ; GC des contenus orphelins.

### D11 — Sécurité et traitement des contenus non fiables
Tout contenu d'artefact (y compris généré par un LLM) est une **donnée non fiable** : jamais exécuté, jamais interprété comme instruction/règle/permission. Défenses :
- validation de schéma stricte et bornes (taille, profondeur, nombre d'éléments, longueurs) ;
- Markdown restreint, rejet du HTML brut/scripts/URLs exécutables ;
- identifiants et refs contrôlés (pas de traversée de chemin, pas de lien inter-scope) ;
- aucune évaluation dynamique, aucun template exécutable, aucun import de plugin depuis un artefact ;
- analyse sémantique : contenu délimité et étiqueté non fiable, prompt système séparé, sortie parsée strictement et traitée comme advisory ;
- contrôle d'accès par rôle au niveau application, refus par défaut ;
- journalisation expurgée (pas de secrets, pas de contenu intégral non nécessaire), audit infalsifiable ;
- fail-closed sur contenu manquant/corrompu, hash divergent, règle/politique indisponible.

### D12 — Indépendance et cas limites
Le moteur ne dépend ni des fichiers, ni du CLI, ni du format OpenSpec ; il ne connaît ni GitHub, ni workflow. Les adaptateurs d'import/export (ex. import d'OpenSpec ou rendu Markdown) sont hors périmètre et ne peuvent qu'alimenter des contenus canoniques soumis aux mêmes validations. Les schémas et règles sont publiés par des opérateurs/mainteneurs via des commandes d'administration hors agents ; les agents ne peuvent pas les modifier. Les approbations `POLICY_AUTO` sont limitées aux types/profils explicitement configurés ; les types normatifs (PRD, spécifications, architecture, plan) sont `HUMAN` par défaut.

### D13 — Tests et qualité (attendus d'implémentation M2)
- Domaine : canonicalisation/hash (propriétés, cas limites, doublons, Unicode, profondeur), value objects, agrégats, machines de statut, invariants, services de couverture/cycles/obsolescence.
- Validation : schémas JSON Schema, parité Pydantic/JSON Schema, validations structurelle/dépendances/métier, versions de règles, rapports immuables, `NEEDS_REVIEW`, analyse sémantique simulée (advisory uniquement).
- Approbations : liées au hash, expiration/révocation, invalidation, `APPROVED`/`SUPERSEDED` atomiques, aucun agent approbateur, distinction avec workflow.
- Traçabilité : identifiants stables, doublons rejetés, liens inter-scopes refusés, couverture, tâches orphelines, `chore` justifiées, références externes idempotentes.
- Persistance : tests d'intégration PostgreSQL (Testcontainers), migrations up/down/up, unicité, idempotence, concurrence optimiste, rollback transactionnel, outbox, content store fake/filesystem + intégrité.
- Sécurité : fixtures hostiles/injection de prompt dans les contenus, HTML/script, tailles excessives, accès non autorisé, logs expurgés.
- Architecture : tests d'import/import-linter (domaine pur, application sans adaptateurs, indépendance OpenSpec/FastAPI/Pydantic/SQLAlchemy dans le domaine).
- Conformité d'artefacts générés par LLM : jeux de fixtures « golden » (sorties valides, invalides, ambiguës), tests de non-régression des schémas/règles, tests adversariaux ; les validations déterministes ne dépendent jamais du LLM. Des tests de propriétés vérifient que le hash/canonicalisation est stable et sensible à toute altération.

## Risks / Trade-offs

- **Canonicalisation JSON et contenu Markdown** → un canonicaliseur incomplet crée des hashes divergents ; atténué par une spec de canonicalisation stricte, des tests de propriétés et le rejet des entrées non canoniques/non conformes. Markdown reste un champ texte, jamais la source d'autorité.
- **Contenu en object store + métadonnées en PostgreSQL** → pas de transaction distribuée ; atténué par l'écriture content-addressed idempotente avant transaction, vérification de hash à la lecture et GC des orphelins.
- **Obsolescence en cascade** → risque de marquer trop d'artefacts ; la propagation est volontairement limitée aux dépendances directes enregistrées (`DERIVES_FROM`/refs) et reste un état dérivé `STALE`, sans destruction ni perte d'historique.
- **Analyse sémantique LLM** → coût, variabilité, prompt injection ; atténuée par le rôle strictement consultatif, la provenance, la délimitation des contenus et la décision finale déterministe ou humaine.
- **Graphe de traçabilité volumineux** → agrégats `TraceLink`/`ExternalReference` + requêtes de couverture plutôt qu'un agrégat géant ; révisions de scope et index dédiés ; à surveiller en charge.
- **Versionnement des schémas** → fragmentation des validateurs ; politique de compatibilité et de dépréciation à préciser (OQ-17), schémas archivés immuables.
- **Approbation liée au hash** → friction et invalidations fréquentes ; assumé comme garantie d'intégrité ; l'UX devra expliquer les motifs d'obsolescence.
- **Sur-ingénierie** → limiter les types, règles et ports au besoin M2 ; pas de moteur de workflow, de graphe générique ou de format propriétaire.

## Open Questions

- **OQ-17** : politique de compatibilité/évolution des schémas d'artefacts (fenêtre N/N-1, dépréciation, outillage de migration) et format exact du sous-ensemble Markdown autorisé.
- **OQ-18** : contrat détaillé de l'analyse sémantique (fournisseur, prompts, seuils de confiance, traitement des constats non résolus) — à trancher avec OQ-02/OQ-07 avant les agents.
- **OQ-19** : granularité de la rétractation/correction des liens de traçabilité et portée exacte des règles de couverture par type de changement/profil.
- **OQ-20** : interface d'administration des schémas, profils et jeux de règles (CLI/API/versionnement Git) et rôles autorisés.
- Les questions ouvertes M0/M1 préalables à l'implémentation restent : OQ-03 (stockage objet), OQ-04 (authentification approbateurs), OQ-05 (seuils/approbations), OQ-06 (rétention).
