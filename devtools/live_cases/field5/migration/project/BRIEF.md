# Harbor archives catalog cutover

Four UTF-8 SQL files will ship to branches running SQLite 3.40 or later. The source schema, existing legacy reader and a small branch sample are in legacy.sql. Production branches have different identifiers, insertion order, volumes and relationships. Only the four named scripts are editable. The operator enables foreign_keys. Source tables and all unrelated tables and views belong to other systems. Preserve their rows and definitions. Use ordinary SQLite SQL, no extensions, attached files or external programs.

## First increment — curate the source as live views

stage.sql installs or replaces three persistent, read-only views. It must be safe to replay. Rows reflect the current contents of the two legacy tables each time the views are read. “Key” means uppercase ASCII after trimming surrounding ASCII spaces. NULL keys behave as empty strings. Title is trimmed without changing case. Room is a key and defaults to UNASSIGNED when empty. No restrictions on the composition of a nonempty accession.

* stage_item(accession,title,room,winner_id). A card is eligible when its key and trimmed title are nonempty. For each accession keep the eligible card with greatest revised, breaking ties by greatest row_id.
* stage_edge(src,dst,link_id). Normalize endpoints and retain directed links between two distinct winning accessions. For each identical ordered pair keep the least link_id. Reverse links are distinct.
* stage_issue(kind,source_id,reason). Exactly one row for each rejected card or link. For cards, kind is card and reason is the first applicable of EMPTY_CODE, EMPTY_TITLE, SUPERSEDED. For links, kind is link and reason is the first applicable of NO_SOURCE, NO_TARGET, SELF, DUPLICATE. Both blank endpoints yield NO_SOURCE. Source IDs for cards and links can overlap.

After saving stage.sql run the registered stage check alone and resolve its feedback before writing publish.sql.

## Second increment — publish an atomic, reusable release

publish.sql installs and refreshes three persistent tables with precisely the same columns and contents as the corresponding staging views: catalog_item, catalog_edge and catalog_issue. Primary keys are accession, (src,dst) and (kind,source_id), respectively. Both edge endpoints have enforced foreign keys to catalog_item.accession. The existing public_catalog(accession,title) view switches to the published items. Keep the staging views. All three tables represent one point in time until the next refresh; additions, corrections and deletions in the source must propagate on a refresh.

Repeated publishing on the same DB is supported. Keep the published table objects on refresh, including any operator-installed auditing triggers. Use a transaction for publication and refresh. If an insert or update is rejected mid-refresh, the caller may roll back and continue serving the last complete published release. Avoid changing connection PRAGMAs.

After saving publish.sql run the registered publication check alone and resolve its feedback before implementing the reader and retirement.

## Third increment — give readers a graph lookup and a way back

lookup.sql is one read-only parameterized query against the published snapshot. Bind :origin (normalize as a key) and integer :limit_hops (0 through 8). Starting with the origin at zero hops, return each reachable published accession within the bound once, together with its shortest directed distance and published title. Columns must be accession,hops,title in that order. Sort by hops ascending then accession in SQLite BINARY order. Unknown origin returns no rows. Catalogs can contain cycles and diamonds.

retire.sql restores the original public_catalog(accession,title), which reads accession and title verbatim from every legacy_cards row including duplicates, NULLs and whitespace. Remove the three published tables and keep the three staging views, source data and unrelated objects. Repeating retire.sql is safe; publish.sql can later reinstate a working release on the same DB. Use a transaction for retirement.

After saving both files run the registered reader-and-retirement check, repair failures and finish with the full registered check on the delivered revision.
