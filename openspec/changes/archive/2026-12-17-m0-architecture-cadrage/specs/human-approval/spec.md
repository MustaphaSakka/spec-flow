# Spec Delta — Human Approval

## Purpose

Organiser les validations humaines conditionnelles du workflow : demandes contextualisées, décisions liées à une version précise d'artefact, rejet, expiration, révocation et séparation des responsabilités.

## ADDED Requirements

### Requirement: Demande d'approbation contextualisée
Toute demande d'approbation SHALL présenter l'artefact concerné avec sa version et son hash, la règle de politique qui l'exige, un résumé des risques et l'échéance de la demande ; elle MUST NOT se limiter à un texte libre non rattaché à un artefact.

#### Scenario: Demande avant création de PR
- **WHEN** le workflow atteint une porte d'approbation avant création de PR
- **THEN** la demande affiche la spécification, le plan, le diff, les preuves de tests, les résultats de revue et le hash des artefacts concernés

#### Scenario: Demande rejetée par la politique
- **WHEN** une demande est créée sans artefact de référence ou sans règle de politique applicable
- **THEN** la demande est refusée et aucune notification n'est envoyée

### Requirement: Règles d'approbation conditionnelles
La politique d'approbation SHALL déterminer les portes humaines requises en fonction du risque évalué ; les changements touchant des zones sensibles, les modifications incompatibles de contrat, les dépassements de seuils ou les dérogations à une porte qualité MUST toujours exiger une approbation humaine.

#### Scenario: Changement à faible risque
- **WHEN** un changement est classé à faible risque et ne déclenche aucune règle obligatoire
- **THEN** les portes conditionnelles sont ignorées conformément à la politique et le workflow poursuit son cours

#### Scenario: Changement sensible
- **WHEN** un changement modifie un chemin classé sensible par la politique du dépôt
- **THEN** une approbation humaine est exigée avant toute Pull Request, même si les autres portes sont satisfaites

### Requirement: Décision liée à une version d'artefact
Chaque décision SHALL être enregistrée avec l'identité de l'approbateur, l'horodatage, la décision (`approved` ou `rejected`), le motif éventuel et le hash exact de l'artefact évalué ; l'approbation MUST devenir invalide si l'artefact change.

#### Scenario: Approbation d'une version précise
- **WHEN** un humain autorisé approuve une spécification de hash H
- **THEN** la décision est enregistrée pour le hash H et n'autorise aucune autre version de cette spécification

#### Scenario: Artefact modifié après approbation
- **WHEN** l'artefact approuvé est remplacé par une version de hash différent
- **THEN** l'approbation précédente n'est plus considérée comme valide pour la nouvelle version

### Requirement: Rejet et demande de révision
En cas de rejet, l'orchestrateur SHALL remettre le workflow sur l'étape de révision appropriée avec le motif fourni, sans permettre la création de PR ni la poursuite automatique.

#### Scenario: Rejet de la spécification
- **WHEN** un approbateur rejette la spécification avec un motif
- **THEN** le workflow revient à l'étape de spécification avec le motif transmis comme retour et aucune exécution de code n'est planifiée

### Requirement: Expiration et révocation
Toute demande d'approbation SHALL avoir une échéance ; une demande expirée ou une approbation révoquée avant consommation MUST ne plus autoriser la transition correspondante.

#### Scenario: Approbation expirée
- **WHEN** une décision positive est reçue après l'échéance de la demande
- **THEN** la décision est refusée et le workflow reste suspendu

#### Scenario: Révocation avant reprise
- **WHEN** une approbation valide est révoquée avant que l'orchestrateur ne consomme la transition
- **THEN** la transition n'est pas exécutée et le workflow revient en attente ou est escaladé selon la politique

### Requirement: Séparation des responsabilités
Un agent SHALL NOT valider une approbation ; seul un humain authentifié et autorisé pour le périmètre concerné MUST pouvoir approuver ou rejeter, et le proposant MUST NOT s'auto-approuver lorsque la politique impose une double vérification.

#### Scenario: Auto-approbation interdite
- **WHEN** l'auteur d'une proposition tente de l'approuver alors que la politique exige un autre approbateur
- **THEN** la décision est rejetée et la tentative est auditée

#### Scenario: Approbateur non autorisé
- **WHEN** un utilisateur sans rôle suffisant pour le dépôt ou le workflow tente d'approuver
- **THEN** la décision est refusée avec un refus d'autorisation
