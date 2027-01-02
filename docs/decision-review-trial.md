# Decision review trial

This trial started January 1, 2027 and applies only to MXZ. It is not a fleet rule.

## Which choices count

A decision is a choice visible from outside a module. Examples include behavior
a user or another module can observe, the shape of shared data, how a module is
structured, and the interface it offers. Internal implementation details do
not count.

## How to record a decision

This repository has no decision folder yet. For the first new decision, create
`docs/decisions/`. Keep one decision per file and name it
`YYYY-MM-DD-short-title.md`. Do not backfill earlier decisions.

In each record, state what was decided, which alternatives were rejected and
why, who decided, and whether the decision is current or superseded. Use a
role such as “project owner” to identify a private individual.

When a decision changes, write a new record that names the record it replaces.
Mark the old record as superseded. Leave the rest of it intact and keep it
in the repository.

## What the reviewer does

Add decision review to the existing fresh-session code review. The reviewer
still reruns the tests, reviews the code, and gives the usual verdict.

The owner judges the product and does not read code. For each decision the
change introduces or revises, explain in plain language what MXZ will do
differently, which alternatives were rejected, and whether the record is
current or superseded.
