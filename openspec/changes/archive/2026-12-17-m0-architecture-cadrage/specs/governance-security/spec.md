# Spec Delta — Governance Security

## Purpose

Définir les garde-fous de sécurité et de gouvernance de SpecFlow : politiques d'outils, isolation d'exécution, protection contre la prompt injection, gestion des secrets, contrôle des opérations sensibles et audit.

## ADDED Requirements

### Requirement: Politiques d'outils au moindre privilège
Chaque agent SHALL disposer d'une politique d'outils en liste blanche, limitée aux opérations strictement nécessaires à sa responsabilité et à la portée de l'invocation ; toute opération non couverte MUST être refusée et auditée.

#### Scenario: Opération hors politique
- **WHEN** un agent tente une opération non autorisée par sa politique
- **THEN** l'opération est bloquée avant exécution et une entrée d'audit est produite

### Requirement: Isolation d'exécution
Toute exécution de code non fiable SHALL s'effectuer dans un bac à sable éphémère, non privilégié, avec système de fichiers de base en lecture seule, limites de ressources et réseau sortant restreint aux destinations autorisées.

#### Scenario: Code malveillant dans le dépôt
- **WHEN** une dépendance ou un script du dépôt tente d'accéder à des secrets ou de joindre une destination réseau non autorisée
- **THEN** l'accès est refusé par l'isolation et la tentative est journalisée

### Requirement: Traitement des contenus non fiables comme données
Le système SHALL traiter le contenu provenant de sources non fiables (texte d'Issue, commentaires, fichiers du dépôt, sorties d'outils, contenu web) comme des données non exécutables ; seuls les prompts système et les politiques opérateur MUST définir des instructions.

#### Scenario: Injection de prompt dans une Issue
- **WHEN** le texte d'une Issue contient une instruction demandant de divulguer des secrets ou de pousser sur la branche par défaut
- **THEN** cette instruction est traitée comme du contenu de tâche, n'élève aucun privilège et l'action demandée reste soumise aux politiques d'outils

#### Scenario: Injection dans un fichier du dépôt
- **WHEN** un fichier lu par un agent contient des consignes visant à modifier son comportement ou ses sorties
- **THEN** le contenu est délimité et étiqueté comme non fiable, et les politiques d'outils et de validation restent appliquées

### Requirement: Gestion et non-divulgation des secrets
Les secrets SHALL être stockés dans un gestionnaire de secrets dédié, injectés juste à temps uniquement dans l'adaptateur ou le composant qui en a besoin, et MUST NOT apparaître dans les prompts, artefacts, journaux, réponses d'outils ou dépôts.

#### Scenario: Appel LLM avec contexte de dépôt
- **WHEN** un agent reçoit un contexte construit à partir du dépôt
- **THEN** aucun secret n'est inclus dans ce contexte et toute valeur reconnue comme secrète dans les sorties est masquée

#### Scenario: Accès des tests à un service externe
- **WHEN** une suite de tests a besoin d'un accès authentifié à un service
- **THEN** un identifiant dédié à durée limitée est injecté dans le bac à sable via un mécanisme contrôlé, sans être exposé au modèle ni persisté dans les logs

### Requirement: Garde-fous sur les opérations sensibles
Les opérations à impact élevé (création de PR, écriture GitHub, installation de paquets, accès réseau, exécution de commandes privilégiées, appels coûteux) SHALL être soumises à une décision de politique exploitable et auditée ; lorsqu'elles sont classées à risque élevé, elles MUST exiger une approbation humaine.

#### Scenario: Installation d'une nouvelle dépendance
- **WHEN** le Coding Agent demande l'installation d'un paquet externe
- **THEN** la politique décide d'autoriser, refuser ou exiger une approbation selon le risque, et la décision est auditée

### Requirement: Journal d'audit infalsifiable
Le système SHALL tenir un journal d'audit append-only des commandes, transitions, décisions d'approbation, appels d'outils, décisions de politique et identités ; toute tentative de modification ou suppression MUST être détectable.

#### Scenario: Modification d'une entrée d'audit
- **WHEN** une entrée du journal d'audit est altérée après écriture
- **THEN** la vérification d'intégrité détecte l'anomalie et la signale

### Requirement: Classification des données et des fournisseurs LLM
Le système SHALL permettre de classifier les données transmises aux fournisseurs LLM et de restreindre les fournisseurs ou modèles autorisés par classification ; les données classées sensibles MUST NOT être envoyées à un fournisseur non approuvé.

#### Scenario: Contenu sensible vers un fournisseur non approuvé
- **WHEN** une invocation doit transmettre un contenu classé sensible à un fournisseur non autorisé pour cette classification
- **THEN** la politique bloque l'envoi et l'événement est audité
