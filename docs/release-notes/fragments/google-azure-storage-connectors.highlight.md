### Connect Google Cloud Storage and Azure Blob Storage

Two new connector types bring media in from a Google Cloud Storage bucket or an Azure Blob
Storage container. You deploy one small template in your own cloud account; from then on a
new or changed object becomes an asset within seconds, and a daily full check catches
anything an event missed. Media Lake signs in to your cloud with a short-lived identity, so
no cloud key is stored, and it never writes to or deletes from your storage. Each asset
shows where its original lives, and the connector counts what is in the source before the
first copy so you can see the size of the job first.
