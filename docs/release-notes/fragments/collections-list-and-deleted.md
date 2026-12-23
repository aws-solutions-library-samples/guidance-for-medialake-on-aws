- **collections:** The collections list is at `/collections`. `/collections/all` is gone, so update
  any saved link to it.
- **collections:** **Show deleted** moved from the tree into **Filters**, and now lists every
  deleted collection you may recover, whenever it was deleted, with what was under it. Before, it
  showed only collections deleted since the page was opened. The cards still show live collections
  only.
- **collections:** `GET /collections` and `GET /collections/{id}/children` take `includeDeleted=true`. They
  then also return the deleted collections the caller may recover: the owner, an owner or admin of
  the owning team, or a tenant admin. Nobody else sees a deleted collection.
- **collections:** On a phone-width screen the page title no longer runs under **Manage collection
  types**, and **Create** is no longer cut off: the two buttons sit below the title.
- **ui:** A card grid no longer leaves a card-high gap between rows after it changes its column
  count or card size. It showed on the collections list, whose cards are shorter than asset cards.
