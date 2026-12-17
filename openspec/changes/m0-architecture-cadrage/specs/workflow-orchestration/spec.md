# Spec Delta — Workflow Orchestration

## Purpose

Piloter de façon déterministe et durable le cycle de vie d'un workflow SpecFlow, depuis la prise en charge d'une Issue jusqu'à la Pull Request ou l'annulation, en découplant les décisions d'état des agents.

## ADDED Requirements

### Requirement: Orchestrateur unique propriétaire de l'état
L'orchestrateur SHALL être le seul composant autorisé à faire évoluer l'état d'un workflow. Les agents, les adaptateurs externes et les humains MUST agir via des commandes explicites, jamais en modifiant l'état directement.

#### Scenario: Un agent tente de modifier l'état
- **WHEN** un agent retourne une sortie contenant un état cible ou une transition
- **THEN** l'orchestrateur ignore cette instruction d'état et n'applique que sa propre transition selon la machine à états

#### Scenario: Commande humaine sur un workflow suspendu
- **WHEN** un humain approuve un artefact en attente
- **THEN** l'orchestrateur enregistre la décision puis planifie lui-même la transition autorisée correspondante

### Requirement: Transitions explicites et validées
L'orchestrateur SHALL appliquer uniquement les transitions déclarées dans la machine à états ; toute transition non autorisée MUST être rejetée et journalisée sans modifier l'état courant.

#### Scenario: Transition interdite
- **WHEN** une commande de reprise est reçue pour un workflow dont l'état courant n'accepte pas cette transition
- **THEN** la commande est rejetée avec un conflit explicite, l'état reste inchangé et le rejet est audité

#### Scenario: État terminal
- **WHEN** un workflow est dans un état terminal (`COMPLETED`, `FAILED`, `CANCELLED`)
- **THEN** aucune transition supplémentaire n'est acceptée

### Requirement: Persistance durable avant effet de bord
L'orchestrateur SHALL persister l'état, la transition et les événements associés avant de déclencher tout effet de bord externe ; après un crash, la reprise MUST repartir du dernier point de persistance durable sans réexécuter un effet déjà confirmé.

#### Scenario: Crash après persistance de l'état
- **WHEN** le processus s'arrête après avoir persisté le passage à `IMPLEMENTING` mais avant d'invoquer le Coding Agent
- **THEN** au redémarrage, l'orchestrateur reprend à l'état `IMPLEMENTING` et planifie l'invocation non encore confirmée

#### Scenario: Crash après confirmation d'un effet externe
- **WHEN** une Pull Request a été créée sur GitHub et enregistrée comme effet confirmé, puis le processus redémarre
- **THEN** la reprise ne crée pas de seconde Pull Request et suit la transition depuis l'effet confirmé

### Requirement: Idempotence des commandes et des étapes
Chaque commande et chaque étape SHALL porter une clé d'idempotence persistée ; la réception multiple d'une même clé MUST produire un seul effet et retourner le résultat déjà enregistré.

#### Scenario: Commande dupliquée
- **WHEN** la même commande d'approbation est envoyée deux fois avec la même clé d'idempotence
- **THEN** une seule décision est enregistrée et la seconde requête retourne le même résultat sans nouvelle transition

#### Scenario: Livraison au moins une fois d'un événement
- **WHEN** un événement interne est livré deux fois à un handler
- **THEN** le handler détecte l'identifiant d'événement déjà traité et n'applique pas deux fois ses effets

### Requirement: Suspension et reprise sur validation humaine
Lorsqu'un point de validation est requis, l'orchestrateur SHALL passer le workflow dans un état suspendu dédié, libérer les ressources d'exécution et ne le reprendre que sur décision conforme à la version d'artefact en attente.

#### Scenario: Entrée en attente d'approbation
- **WHEN** l'orchestrateur atteint un point de validation requis par la politique
- **THEN** il persiste l'état `AWAITING_*`, crée une demande d'approbation liée au hash de l'artefact et n'invoque plus d'agent tant que la décision n'est pas reçue

#### Scenario: Reprise après approbation
- **WHEN** une décision d'approbation valide est reçue pour l'artefact en attente
- **THEN** l'orchestrateur reprend le workflow vers l'état suivant autorisé

### Requirement: Gestion bornée des erreurs et reprise
L'orchestrateur SHALL classifier chaque échec en erreur transitoire ou permanente, appliquer une politique de nouvelle tentative bornée avec backoff aux erreurs transitoires, et faire échouer le workflow avec un motif explicite en cas d'erreur permanente ou d'épuisement des tentatives.

#### Scenario: Erreur transitoire d'adaptateur
- **WHEN** un appel GitHub échoue avec une erreur réseau temporaire
- **THEN** l'orchestrateur planifie une nouvelle tentative selon la politique de backoff et enregistre la tentative

#### Scenario: Erreur permanente d'agent
- **WHEN** un agent échoue de façon permanente ou dépasse le nombre maximal de tentatives
- **THEN** le workflow passe à `FAILED` avec la cause et les diagnostics, et aucune transition vers la création de PR n'est planifiée

### Requirement: Événements de workflow durables
Chaque transition d'état SHALL produire un événement métier nommé, persistant dans la même transaction que le changement d'état et publié de manière fiable au moins une fois vers les consommateurs.

#### Scenario: Publication après commit
- **WHEN** une transition d'état est validée
- **THEN** l'événement correspondant est enregistré atomiquement avec l'état et devient disponible à la publication

### Requirement: Annulation et compensation
Une demande d'annulation SHALL amener le workflow vers `CANCELLED` dès que l'étape en cours atteint un point sûr, sans jamais créer de nouvelle Pull Request, et MUST enregistrer les effets déjà produits pour compensation ou nettoyage.

#### Scenario: Annulation pendant l'implémentation
- **WHEN** une annulation est demandée pendant l'état `IMPLEMENTING`
- **THEN** l'orchestrateur arrête la planification des étapes suivantes, passe à `CANCELLED` à la fin de l'invocation courante et enregistre l'espace de travail à nettoyer

#### Scenario: Annulation demandée sur un état terminal
- **WHEN** une annulation est demandée sur un workflow déjà `COMPLETED`
- **THEN** la demande est rejetée et l'état terminal reste inchangé

### Requirement: Budgets d'exécution
L'orchestrateur SHALL faire respecter les budgets de tokens, de coût et de durée définis pour un workflow et MUST bloquer la poursuite automatique lorsque le budget est épuisé.

#### Scenario: Dépassement de budget
- **WHEN** le coût cumulé d'un workflow atteint le plafond configuré
- **THEN** l'orchestrateur suspend ou termine le workflow selon la politique et émet une alerte de budget
