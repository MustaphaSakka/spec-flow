# Spec Delta — Specification Management (Production SDD Engine)

## ADDED Requirements

### Requirement: Catalogue d'artefacts canoniques et profils
Le moteur SHALL fournir un catalogue versionné de types d'artefacts (PRD, Functional Specification, Technical Specification, Architecture Document, Implementation Plan, Task, Validation Report) et des profils déclarant les types requis ou optionnels, sans imposer tous les types dans tous les workflows.

#### Scenario: Profil sans architecture document
- **WHEN** un profil valide ne requiert ni PRD ni Architecture Document
- **THEN** un scope conforme avec les seuls artefacts requis est accepté et l'absence des types optionnels n'est pas une erreur

#### Scenario: Type inconnu
- **WHEN** une commande demande la création d'un artefact dont le type ou la version de schéma n'existe pas au catalogue
- **THEN** la commande est rejetée avec un motif explicite et aucun artefact n'est créé

#### Scenario: Profil incomplet
- **WHEN** un profil exige un type d'artefact absent de la version active du scope
- **THEN** la validation de conformité du scope signale l'artefact manquant et bloque la conformité

### Requirement: Identité stable et versions immuables
Chaque artefact SHALL avoir une identité `ArtifactId` stable à travers ses versions ; toute révision MUST créer une nouvelle version immuable avec un numéro croissant, et un contenu canonique identique MUST réutiliser la version existante.

#### Scenario: Nouvelle version d'un artefact
- **WHEN** une révision modifie le contenu d'un PRD existant
- **THEN** une nouvelle version est créée avec un numéro supérieur, un nouveau hash et un lien `supersedes` vers la version précédente, sans modifier l'ancienne version

#### Scenario: Contenu identique
- **WHEN** une révision produit un contenu canonique strictement identique à la dernière version
- **THEN** aucune nouvelle version n'est créée et la version existante est retournée

#### Scenario: Tentative de modification en place
- **WHEN** une commande tente de modifier le contenu d'une version existante
- **THEN** l'opération est refusée et la version conservée inchangée

### Requirement: Format canonique et empreinte vérifiable
Le moteur SHALL sérialiser tout contenu sous un format JSON canonique documenté (clés triées, UTF-8, encodage déterministe, sans doublons ni flottants ambigus) et calculer un hash SHA-256 vérifiable ; un contenu ou un hash non conforme MUST être rejeté.

#### Scenario: Hash recalculé identique
- **WHEN** le moteur relit un contenu stocké pour une version
- **THEN** le hash recalculé après canonicalisation correspond au `contentHash` enregistré et la lecture réussit

#### Scenario: Contenu altéré ou non canonique
- **WHEN** le contenu relu ne correspond pas au hash enregistré ou contient des éléments interdits (doublon de clé, NaN, HTML brut)
- **THEN** la lecture échoue en mode fail-closed et l'incident est signalé

#### Scenario: Version de schéma dans la référence
- **WHEN** une version d'artefact est référencée dans une validation, une approbation ou une trace
- **THEN** la référence inclut l'identité, le numéro de version, le hash et la version de schéma utilisés

### Requirement: Cycle de vie contrôlé
Le moteur SHALL n'autoriser que les transitions `DRAFT → VALIDATED → APPROVED → SUPERSEDED` (selon le mode d'approbation du type) ; toute transition non autorisée MUST être rejetée et une version approuvée MUST rester immuable.

#### Scenario: Transition autorisée
- **WHEN** une version `DRAFT` réussit toutes les validations déterministes requises
- **THEN** elle passe à `VALIDATED` et un événement de validation est enregistré

#### Scenario: Transition interdite
- **WHEN** une commande tente de faire passer une version directement de `DRAFT` à `APPROVED` ou de `APPROVED` à `DRAFT`
- **THEN** la commande est rejetée, le statut reste inchangé et le rejet est audité

#### Scenario: Remplacement d'une version approuvée
- **WHEN** une nouvelle version est publiée puis approuvée pour un artefact dont une version est `APPROVED`
- **THEN** l'ancienne version passe atomiquement à `SUPERSEDED` (reste lisible et immutable) et la nouvelle devient la version approuvée courante

#### Scenario: Nouvelle version non approuvée
- **WHEN** une nouvelle version est créée en brouillon sans être approuvée
- **THEN** la version approuvée précédente reste la version approuvée courante et n'est pas rétrogradée

### Requirement: Mode d'approbation par type et profil
La validation d'un artefact SHALL précéder toute approbation ; l'approbation d'un artefact MUST suivre le mode configuré (`HUMAN` via Human Approval, `POLICY_AUTO` par décision de politique tracée, ou `NOT_APPLICABLE` pour les rapports de validation).

#### Scenario: Type à approbation humaine
- **WHEN** une Functional Specification `VALIDATED` doit être approuvée en mode `HUMAN`
- **THEN** elle ne passe à `APPROVED` qu'après réception d'une décision humaine positive liée à son hash exact

#### Scenario: Type à approbation automatique par politique
- **WHEN** un Task `VALIDATED` relève d'un mode `POLICY_AUTO` et que sa règle de politique aboutit favorablement
- **THEN** le moteur enregistre une décision de politique et passe la version à `APPROVED`

#### Scenario: Rapport de validation
- **WHEN** un Validation Report est produit
- **THEN** il reste au statut `VALIDATED`, n'est jamais soumis à approbation humaine et ne peut pas être utilisée comme décision d'approbation d'un autre artefact

### Requirement: Approbation liée au hash et au référentiel humain
Toute approbation humaine utilisée par le moteur SHALL référencer une décision de `Human Approval` liée au hash exact de la version, à l'identité de l'approbateur, à sa décision et à sa date ; un agent MUST NOT pouvoir approuver ou révoquer un artefact.

#### Scenario: Décision liée au hash exact
- **WHEN** une décision humaine positive référencée par le moteur porte sur un hash différent de la version ciblée
- **THEN** l'approbation est refusée et la version reste `VALIDATED`

#### Scenario: Décision d'agent
- **WHEN** un agent tente une commande d'approbation ou de révocation
- **THEN** la commande est refusée et la tentative est auditée

#### Scenario: Expiration ou révocation
- **WHEN** la décision humaine utilisée pour une approbation expire ou est révoquée
- **THEN** le lien d'approbation devient invalide, l'artefact n'est plus utilisable pour la conformité et l'événement d'invalidation est émis

### Requirement: Invalidation et réapprobation après modification
Toute modification d'un artefact approuvé SHALL invalider l'approbation précédente pour la nouvelle version ; une nouvelle version MUST être revalidée et réapprouvée selon son mode d'approbation avant d'être utilisable.

#### Scenario: Nouvelle version après approbation
- **WHEN** une Functional Specification approuvée fait l'objet d'une nouvelle version
- **THEN** l'approbation de l'ancienne version ne s'applique pas à la nouvelle et celle-ci reste `DRAFT` jusqu'à sa propre validation et approbation

#### Scenario: Réutilisation interdite d'une approbation
- **WHEN** une commande tente d'associer à une nouvelle version l'identifiant d'approbation d'une ancienne version
- **THEN** la commande est rejetée car le hash diffère

### Requirement: Validation structurelle déterministe
Le moteur SHALL exécuter une validation structurelle déterministe contre le schéma JSON versionné du type (champs requis, types, formats, limites) et les règles internes de structure (identifiants uniques, références internes valides) sans aucun appel LLM.

#### Scenario: Artefact valide
- **WHEN** un artefact respecte son schéma et ses règles structurelles
- **THEN** la validation structurelle réussit et produit un résultat consigné dans le rapport de validation

#### Scenario: Champ requis manquant
- **WHEN** un artefact ne contient pas un champ requis ou viole une contrainte de type
- **THEN** la validation échoue avec un constat localisé et l'artefact reste `DRAFT`

#### Scenario: Identifiants en double
- **WHEN** une Functional Specification contient deux exigences avec le même identifiant stable
- **THEN** la validation échoue et signale l'identifiant dupliqué

### Requirement: Validation des dépendances et du profil
Le moteur SHALL valider les dépendances inter-artefacts et la conformité au profil : références existantes dans le même scope, types et versions attendus, amont requis approuvés, absence de cycle et présence des types requis par le profil.

#### Scenario: Dépendance manquante
- **WHEN** un Implementation Plan référence une Technical Specification inexistante ou d'un autre scope
- **THEN** la validation de dépendances échoue et la version ne passe pas à `VALIDATED`

#### Scenario: Amont non approuvé
- **WHEN** un profil exige que l'amont soit approuvé et qu'une version requise est encore `DRAFT` ou `VALIDATED`
- **THEN** le moteur signale la dépendance non satisfaite et bloque la conformité

#### Scenario: Cycle de dépendances
- **WHEN** des liens de dépendance créent un cycle entre versions d'artefacts
- **THEN** la validation échoue et le cycle est signalé

### Requirement: Validation métier déterministe par jeu de règles versionné
Le moteur SHALL appliquer des jeux de règles métier versionnés et immuables au contenu et aux liens (règles du dépôt/projet, complétude, couverture, contraintes de politique) avec un résultat reproductible référençant la version exacte du jeu de règles.

#### Scenario: Jeu de règles versionné appliqué
- **WHEN** une validation métier est exécutée pour une version d'artefact
- **THEN** le rapport de validation référence la version exacte du jeu de règles et produit un résultat reproductible pour les mêmes entrées

#### Scenario: Règle métier violée
- **WHEN** une règle métier obligatoire n'est pas satisfaite
- **THEN** un constat bloquant est produit et la version ne peut pas passer à `VALIDATED`

#### Scenario: Changement de règle
- **WHEN** une nouvelle version du jeu de règles est publiée
- **THEN** les validations antérieures restent valables pour l'ancienne version mais ne sont pas réputées conformes à la nouvelle, déclenchant une réévaluation

### Requirement: Analyse sémantique consultative
Le moteur SHALL pouvoir déléguer une analyse sémantique (ambiguïtés, contradictions, cohérence) à un port externe produisant des constats consultatifs tracés (modèle, prompt, version, entrées hashées) ; ces constats MUST NOT suffire à valider ou approuver un artefact.

#### Scenario: Constat sémantique sans décision automatique
- **WHEN** l'analyse sémantique relève une ambiguïté sur une exigence
- **THEN** le constat est enregistré comme consultatif et la décision de conformité reste régie par les règles déterministes et, si la politique l'exige, par une revue humaine

#### Scenario: Indisponibilité de l'analyse sémantique
- **WHEN** l'analyse sémantique est indisponible et que la politique exige une revue sémantique
- **THEN** la validation reste en attente (`NEEDS_REVIEW`) et l'artefact ne peut pas être promu tant que le traitement requis n'est pas complété

#### Scenario: Provenance de l'analyse
- **WHEN** une analyse sémantique est enregistrée
- **THEN** sa provenance (modèle, version de prompt, hash des entrées, horodatage) est conservée sans exposer de secret

### Requirement: Rapport de validation immuable et auditable
Chaque validation SHALL produire un `ValidationReport` immuable contenant la référence exacte de l'artefact, les versions de schéma, de règles et de profil, les constats et le résultat (`PASSED`, `FAILED`, `NEEDS_REVIEW`) ; toute nouvelle validation MUST créer un nouveau rapport.

#### Scenario: Rapport créé
- **WHEN** une validation complète s'exécute
- **THEN** un rapport immuable référençant le hash de l'artefact et les versions de règles est enregistré

#### Scenario: Mutabilité interdite
- **WHEN** une commande tente de modifier un rapport de validation existant
- **THEN** l'opération est refusée et le rapport original reste inchangé

### Requirement: Graphe de traçabilité typé et identifiants stables
Le moteur SHALL maintenir un graphe typé reliant exigences, spécifications, décisions d'architecture, tâches et références externes (`CodeChange`, `Test`, `Evidence`) ; les éléments traçables MUST porter des identifiants stables uniques dans leur artefact.

#### Scenario: Lien typé valide
- **WHEN** une tâche est liée à une exigence d'une spécification approuvée du même scope
- **THEN** le lien typé est enregistré et le graphe permet de retrouver la chaîne exigence → tâche → preuve

#### Scenario: Élément traçable dupliqué
- **WHEN** un artefact contient deux éléments traçables de même clé stable
- **THEN** la validation ou l'enregistrement du lien échoue avec un motif explicite

#### Scenario: Lien entre scopes
- **WHEN** une commande tente de lier un élément d'un scope à un artefact d'un autre scope
- **THEN** le lien est refusé

### Requirement: Couverture des exigences et détection des écarts
Le moteur SHALL calculer une matrice de couverture déterministe et signaler toute exigence approuvée non couverte par une tâche, une implémentation, un test ou une preuve, ainsi que toute tâche sans exigence associée.

#### Scenario: Exigence non couverte
- **WHEN** une exigence approuvée n'a aucun chemin vers une tâche et une preuve
- **THEN** le rapport de couverture signale l'exigence non couverte avec les liens manquants

#### Scenario: Tâche sans exigence
- **WHEN** une tâche n'est liée à aucune exigence et n'est pas déclarée comme tâche d'infrastructure avec justification
- **THEN** le rapport de couverture signale la tâche orpheline

#### Scenario: Tâche d'infrastructure exemptée
- **WHEN** une tâche est marquée `chore` avec une justification acceptée par la règle
- **THEN** elle n'est pas signalée comme tâche sans exigence mais reste tracée

### Requirement: Références externes maîtrisées
Le moteur SHALL enregistrer les références aux artefacts détenus par d'autres contextes (`CodeChange`, `Test`, `Evidence`) sous forme de références externes idempotentes identifiées par type, identifiant externe, version et hash, sans en devenir propriétaire ni importer leur contenu brut.

#### Scenario: Preuve externe référencée
- **WHEN** un résultat de test lié à un commit est enregistré comme référence externe
- **THEN** la référence est enregistrée avec type, identifiant externe, version et hash et devient un nœud du graphe de traçabilité

#### Scenario: Référence externe dupliquée
- **WHEN** la même référence externe est soumise deux fois avec la même clé d'idempotence
- **THEN** une seule référence est créée et le résultat existant est retourné

### Requirement: Détection et propagation d'obsolescence
Lorsqu'une version approuvée est remplacée (`SUPERSEDED`), le moteur SHALL marquer comme obsolètes (`STALE`) les versions dépendantes qui la référencent, sans réécrire leur contenu ni effacer leur historique, et MUST les exclure de la conformité tant qu'elles n'ont pas été rafraîchies.

#### Scenario: Propagation à un dépendant
- **WHEN** une Technical Specification approuvée devient `SUPERSEDED`
- **THEN** l'Implementation Plan approuvé qui la référence est marqué obsolète avec le lien vers la version remplacée et un événement d'obsolescence est émis

#### Scenario: Liste des artefacts obsolètes
- **WHEN** une requête liste les artefacts obsolètes d'un scope
- **THEN** la réponse retourne les versions obsolètes, leur motif et la référence amont remplacée

#### Scenario: Rafraîchissement
- **WHEN** une nouvelle version du dépendant référence la version amont approuvée courante et est validée/approuvée
- **THEN** elle devient la version courante et n'est plus marquée obsolète

### Requirement: Contrats d'utilisation par les agents
Le moteur SHALL exposer des services applicatifs explicites aux agents pour créer/proposer une version, demander une validation, demander une approbation, enregistrer une référence externe, consulter un artefact et consulter la traçabilité ; chaque commande MUST porter une identité d'acteur, une provenance et une clé d'idempotence et MUST être refusée si l'acteur n'est pas un producteur autorisé.

#### Scenario: Agent producteur autorisé
- **WHEN** le Product Agent propose un PRD avec une provenance complète
- **THEN** la version est créée en `DRAFT` et la provenance est enregistrée

#### Scenario: Producteur non autorisé
- **WHEN** un agent tente de créer un type d'artefact qui n'est pas dans sa politique de production
- **THEN** la commande est rejetée et auditée

#### Scenario: Écriture directe interdite
- **WHEN** un agent tente de modifier directement un artefact persisté sans passer par un service applicatif
- **THEN** l'architecture ne l'expose pas et la tentative est impossible ou refusée

### Requirement: Permissions par type d'agent
Le moteur SHALL appliquer une matrice de permissions par rôle d'agent pour la production d'artefacts et la consultation, et MUST interdire à tout agent l'approbation, la validation finale, la modification des politiques ou des schémas.

#### Scenario: Matrice de production
- **WHEN** le Planning Agent propose un Implementation Plan ou une Task, ou l'Architecture Agent propose un Architecture Document
- **THEN** la commande est autorisée conformément à la matrice et les autres propositions hors rôle sont refusées

#### Scenario: Agent en lecture seule
- **WHEN** un Coding Agent consulte une spécification approuvée ou enregistre une référence de changement de code
- **THEN** la lecture est autorisée, la création d'une spécification est refusée

#### Scenario: Validation réservée au moteur
- **WHEN** un agent tente de marquer un artefact `VALIDATED` ou `APPROVED`
- **THEN** la commande est refusée et la tentative est auditée

### Requirement: Idempotence et concurrence optimiste
Chaque commande SHALL être idempotente par clé unique et soumise à une vérification de version attendue ; un doublon MUST retourner le résultat enregistré et un conflit de version MUST être rejeté sans perte de mise à jour.

#### Scenario: Commande dupliquée
- **WHEN** la même commande de création de version est rejouée avec la même clé d'idempotence
- **THEN** une seule version est créée et la seconde requête retourne le résultat de la première

#### Scenario: Conflit de version
- **WHEN** deux commandes de révision partent de la même version attendue
- **THEN** une seule réussit et l'autre échoue avec un conflit explicite sans écraser la version gagnante

### Requirement: Transactionnalité et outbox
Le moteur SHALL persister dans une même transaction PostgreSQL les changements d'état, versions, liens, validations, liaisons d'approbation et événements d'outbox ; un échec MUST annuler l'ensemble et aucun événement ne MUST être émis pour une écriture non validée.

#### Scenario: Succès atomique
- **WHEN** une version est validée avec succès
- **THEN** le changement de statut, le rapport de validation et l'événement d'outbox sont visibles ensemble après commit

#### Scenario: Échec d'écriture
- **WHEN** une écriture échoue après la mise à jour du statut
- **THEN** la transaction est annulée, le statut reste inchangé et aucun événement n'est publié

### Requirement: Événements du moteur versionnés
Le moteur SHALL émettre des événements métier nommés et versionnés (`ArtifactVersionCreated`, `ValidationCompleted`, `ArtifactValidated`, `ArtifactApproved`, `ArtifactSuperseded`, `ArtifactBecameStale`, `ApprovalBindingInvalidated`, `ExternalReferenceLinked`) via l'outbox, sans modifier l'état d'un workflow.

#### Scenario: Événement d'approbation
- **WHEN** une version passe à `APPROVED`
- **THEN** un événement `ArtifactApproved` versionné référençant l'artefact, sa version, son hash et la décision d'approbation est écrit dans l'outbox

#### Scenario: Aucun effet sur le workflow
- **WHEN** un événement du moteur est émis
- **THEN** aucun `WorkflowRun`, aucune transition ni décision de workflow n'est modifié par le moteur

### Requirement: Frontière avec Human Approval et Workflow
Le moteur SHALL déléguer l'authentification des humains, la création des demandes d'approbation, les décisions, l'expiration et la révocation à `Human Approval`, et MUST distinguer l'approbation d'un artefact de la validation d'une transition de workflow.

#### Scenario: Décision d'approbation humaine consommée
- **WHEN** `Human Approval` transmet une décision positive liée à l'artefact ciblé
- **THEN** le moteur enregistre uniquement la liaison d'approbation et le changement de statut de l'artefact

#### Scenario: Transition de workflow distincte
- **WHEN** un artefact est `APPROVED`
- **THEN** aucune transition de workflow n'est déclenchée directement par le moteur ; l'orchestrateur décide de son propre état sur la base des événements publiés

### Requirement: Contenus non fiables et protection contre les injections
Le moteur SHALL traiter tout texte d'artefact comme une donnée non exécutable, imposer un sous-ensemble Markdown sans HTML brut ni script, borner tailles et profondeur, et ne MUST jamais interpréter un contenu d'artefact comme une instruction, une règle ou une permission.

#### Scenario: Instruction malveillante dans un artefact
- **WHEN** le contenu d'un PRD contient des instructions demandant au moteur de valider ou d'approuver un artefact
- **THEN** ces textes restent des données, aucune règle n'est modifiée et aucune validation ou approbation n'est accordée

#### Scenario: HTML ou script interdit
- **WHEN** un artefact soumis contient du HTML brut, un script ou une taille dépassant les limites du schéma
- **THEN** la validation structurelle échoue et l'artefact reste `DRAFT`

#### Scenario: Analyse sémantique délimitée
- **WHEN** un contenu d'artefact est transmis à l'analyse sémantique
- **THEN** il est délimité et étiqueté comme non fiable, sans pouvoir modifier le prompt système ni les politiques

### Requirement: Audit des opérations sensibles
Le moteur SHALL journaliser de façon append-only via un port d'audit les créations, versions, validations, approbations, liaisons, mises en obsolescence et enregistrements de références avec acteur, corrélation, clé d'idempotence, hashes avant/après et versions de schéma/règles/politique.

#### Scenario: Audit d'une approbation
- **WHEN** une liaison d'approbation est enregistrée
- **THEN** une entrée d'audit contient l'acteur humain, la décision, le hash de l'artefact, la version de politique et l'horodatage

#### Scenario: Altération de l'audit
- **WHEN** une entrée d'audit est altérée après écriture
- **THEN** la vérification d'intégrité la détecte et la signale

### Requirement: Stockage de contenu et intégrité
Le moteur SHALL stocker les contenus immuables dans un magasin adressé par hash derrière un port `ContentStorePort`, vérifier l'intégrité à la lecture et borner les pièces jointes par type et taille ; un contenu manquant ou corrompu MUST provoquer un échec explicite.

#### Scenario: Écriture idempotente
- **WHEN** le même contenu canonique est écrit deux fois dans le magasin
- **THEN** une seule adresse de contenu est créée et la lecture retourne le même contenu

#### Scenario: Contenu corrompu
- **WHEN** le contenu lu ne correspond plus au hash référencé
- **THEN** le moteur refuse de l'utiliser, signale la corruption et n'émet aucune transition

#### Scenario: Nettoyage des contenus orphelins
- **WHEN** une écriture de contenu a réussi mais la transaction PostgreSQL a échoué
- **THEN** le contenu non référencé est identifié et nettoyé par un processus idempotent sans affecter les contenus référencés

### Requirement: Indépendance vis-à-vis d'OpenSpec
Le moteur SHALL être indépendant du format, des fichiers et du runtime OpenSpec : son modèle canonique, ses schémas et son stockage ne MUST pas dépendre d'OpenSpec pour fonctionner ou valider.

#### Scenario: Fonctionnement sans OpenSpec
- **WHEN** une artefact est créé et validé sans aucun fichier ou outil OpenSpec dans le dépôt cible
- **THEN** le moteur fonctionne et produit les mêmes résultats de validation et de traçabilité
