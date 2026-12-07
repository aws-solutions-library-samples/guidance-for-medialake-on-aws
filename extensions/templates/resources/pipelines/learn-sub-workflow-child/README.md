# Learn: Sub-workflow Child

The pipeline *Learn: Sub-workflow Parent* calls. On its own it is trivial; the point
is what happens to the parent when this one fails.

## What it does

1. **Invoked by the parent** (`manual-trigger`) — a child is started by its parent the same way you would start it by hand.
2. **Wait 1s** (`delay`).
3. **Echo** (`echo-rs`).

## Making it fail on purpose

Import it with `fail_on_purpose` set to `yes`. The label on the echo node shows the
value so you can tell the two imports apart on the canvas. Then run the parent and
watch the parent's execution fail with the child's error attached — that is failure
propagation, and it is what makes sub-workflows safe to compose.

(Setting the variable changes the label only; to see a real failure, edit the echo
node's upstream so it receives a non-object — a plain string — which `echo-rs`
refuses as a contract error. The guide's chapter 7 walks through it.)

## When to use

When you want a piece of a pipeline to be reusable and independently versioned. A
child is a full pipeline: it has its own executions, its own history, and can be
called from several parents.
