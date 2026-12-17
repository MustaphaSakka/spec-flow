# ADR-0013 — Activation opt-in par label et unicité par Issue

- **Statut** : Accepté (M1)
- **Date** : 2026-12-17
- **Arbitre** : OQ-08 et OQ-09 (M0)

## Contexte

Toute Issue d'un dépôt pourrait déclencher un workflow, mais cela générerait du bruit, des coûts et des surfaces d'abus (n'importe qui ouvre une Issue). Il faut un mécanisme explicite d'opt-in par les mainteneurs et une règle non ambiguë lorsqu'une même Issue produit plusieurs événements (`opened`, `labeled`, `reopened`, `edited`). Sans contrainte, des livraisons concurrentes ou répétées créeraient plusieurs workflows pour une même Issue.

## Décision

### Activation (OQ-09)
- Mode **opt-in par label dédié** configuré par dépôt (`activation_label`, défaut `specflow`).
- Déclencheurs : événement `issues` avec action ∈ `{opened, labeled, reopened}`, Issue `open`, dépôt enregistré et actif, installation et application cibles conformes, **label d'activation présent** dans l'Issue.
- Les autres événements/actions, les Issues sans label, fermées ou d'un dépôt non autorisé sont ignorés (les dépôts non autorisés sont refusés en `403`).
- Le retrait du label après activation n'annule pas l'intake en M1 (l'annulation relèvera de l'orchestrateur).

### Concurrence par Issue (OQ-08)
- Au plus **un `IssueIntake`** et un `WorkflowRequested` par `(repository_id, issue_number)` en M1, garantis par contrainte unique PostgreSQL et clé d'idempotence déterministe `github:issue:{repository_id}:{issue_number}`.
- Les livraisons supplémentaires déclenchantes pour la même Issue sont enregistrées comme doublons sans nouvel événement ; une course concurrente se résout en un gagnant et un doublon propre (pas d'erreur serveur).
- La règle « un seul workflow actif par Issue » sera portée par `workflow` en M2 via une contrainte partielle sur les workflows actifs ; la ré-exécution d'une Issue après terminaison d'un workflow est différée (OQ-15).

## Alternatives considérées

1. **Toutes les Issues déclenchent** : coût et bruit non maîtrisés, Issues de spam/bruit, difficile à révoquer. Écarté.
2. **Opt-in par mention/commande dans un commentaire** : flexible mais parsing de contenu non fiable, permissions d'auteur à vérifier, ambiguïté de déclenchement. Écarté pour M1.
3. **Opt-in par configuration de dépôt « toutes les Issues »** : possible comme extension future d'une politique, mais pas par défaut ; M1 se concentre sur le label.
4. **Plusieurs intakes/workflows par Issue** : utile pour des ré-exécutions, mais nécessite un cycle de vie et une politique de relance non définis ; écarté pour M1.
5. **Unicité seulement à la création du workflow (M2)** : laisserait M1 créer plusieurs intakes/événements pour la même Issue, complexifiant le consommateur. Écarté.

## Conséquences

**Positives**
- Déclenchement explicite, lisible et révocable côté GitHub par les mainteneurs (retrait/suppression du label avant activation).
- Idempotence forte vérifiable dès M1, sans attendre l'orchestrateur.
- Aucune analyse de contenu non fiable pour décider de l'activation : seule la présence d'un label normalisé et l'état sont utilisés.
- Correspondance directe avec les tests « Issue sans label » et « dépôts non autorisés ».

**Négatives / risques**
- Les mainteneurs doivent poser un label ; friction acceptée comme garantie de contrôle.
- Pas de ré-exécution automatique après un workflow terminé ni de nouveau cycle en M1 ; OQ-15 à trancher avant M2/M3.
- Le label retiré après intake ne stoppe pas le traitement futur ; l'annulation devra être un cas d'usage explicite de l'orchestrateur.
- L'unicité « un intake par Issue » devra évoluer avec la notion de cycle pour les relances.

## Références

- [`docs/architecture/github-integration.md`](../architecture/github-integration.md)
- [`docs/architecture/open-questions.md`](../architecture/open-questions.md) (OQ-08, OQ-09, OQ-15)
- [`ADR-0012`](0012-ingestion-github-webhooks-outbox.md)
