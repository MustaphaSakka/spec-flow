# Spec Delta — Agent Execution

## Purpose

Encadrer l'invocation d'agents LLM spécialisés : contexte explicite, sorties structurées et validées, outils bornés par politique, exécution isolée et traçabilité complète de chaque invocation.

## ADDED Requirements

### Requirement: Contrat d'entrée et de sortie structuré
Chaque agent SHALL être invoqué avec un contrat versionné définissant un contexte d'entrée explicite et une sortie structurée ; le runtime MUST rejeter toute sortie non conforme au schéma avant tout effet de bord.

#### Scenario: Sortie conforme
- **WHEN** un agent retourne une sortie conforme au schéma de son contrat
- **THEN** le runtime l'enregistre comme artefact candidat avec son hash et la transmet à l'orchestrateur

#### Scenario: Sortie non conforme
- **WHEN** la sortie d'un agent est invalide, incomplète ou ne respecte pas le schéma attendu
- **THEN** le runtime rejette la sortie, ne déclenche aucun effet de bord et signale une erreur de validation à l'orchestrateur

### Requirement: Contexte fourni par l'orchestrateur
Chaque invocation d'agent SHALL recevoir uniquement le contexte explicite nécessaire à sa tâche, sans accès à un état mutable partagé et sans communication directe avec un autre agent.

#### Scenario: Appel direct entre agents
- **WHEN** un agent tente d'invoquer un autre agent ou de lire un état non fourni dans son contexte
- **THEN** le runtime refuse l'opération et journalise la tentative

#### Scenario: Contexte borné
- **WHEN** le Planning Agent est invoqué
- **THEN** son contexte contient uniquement la spécification approuvée, les éléments d'architecture autorisés et les métadonnées de l'issue nécessaires à la planification

### Requirement: Outils bornés par politique
Le runtime SHALL n'exposer à chaque agent que les outils explicitement autorisés par sa politique et limités à la portée de l'invocation ; tout appel d'outil hors liste MUST être refusé et audité.

#### Scenario: Outil non autorisé
- **WHEN** le Product Agent tente d'écrire un fichier ou d'appeler l'API GitHub
- **THEN** l'appel est refusé par le runtime et une entrée d'audit est créée

#### Scenario: Portée d'outil respectée
- **WHEN** le Coding Agent modifie des fichiers
- **THEN** l'outil d'écriture est limité à l'espace de travail isolé de l'invocation et refuse tout chemin extérieur

### Requirement: Traçabilité complète d'invocation
Chaque invocation d'agent SHALL enregistrer au minimum l'identifiant du workflow, l'agent et sa version, la version du prompt, le fournisseur et le modèle, les hashes des entrées, la sortie produite, les appels d'outils, la latence, les tokens et le coût.

#### Scenario: Audit d'une sortie d'agent
- **WHEN** un artefact produit par un agent est examiné
- **THEN** il est possible de retrouver l'invocation, la version du prompt, le modèle utilisé, les hashes des entrées et la trace des outils appelés

### Requirement: Environnement d'exécution isolé
Toute exécution de code, de commande ou de test déclenchée par un agent SHALL s'effectuer dans un environnement isolé, éphémère et limité en ressources, sans accès aux secrets ni au réseau au-delà des destinations autorisées.

#### Scenario: Exécution de tests
- **WHEN** le Testing Agent exécute la suite de tests
- **THEN** l'exécution se déroule dans un bac à sable éphémère sans secret d'infrastructure et avec des limites CPU, mémoire et durée

### Requirement: Interdiction de l'auto-approbation et des privilèges
Un agent SHALL NOT approuver son propre travail, fusionner une Pull Request, modifier l'état du workflow ou contourner une porte qualité ; ces actions MUST être refusées par le runtime.

#### Scenario: Agent tente de fusionner une PR
- **WHEN** un agent invoque une opération de fusion ou demande cette opération via un outil
- **THEN** le runtime refuse l'opération et journalise l'événement

### Requirement: Classification des échecs d'invocation
Le runtime SHALL classifier chaque échec d'agent (timeout, sortie invalide, refus, erreur d'outil, erreur de fournisseur) et MUST retourner à l'orchestrateur une erreur structurée indiquant si une nouvelle tentative est envisageable.

#### Scenario: Timeout d'un fournisseur LLM
- **WHEN** un appel LLM dépasse le délai configuré
- **THEN** le runtime interrompt l'invocation, retourne une erreur de type timeout classée transitoire et n'expose pas de sortie partielle comme artefact valide
