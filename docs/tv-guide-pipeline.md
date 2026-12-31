# TV guide pipeline

The live TV guide depends on a scheduled export and a separate Jellyfin import.

```mermaid
flowchart LR
    H[HDHomeRun Flex 4K] -->|Device authorization| U[Scheduled export on Ubuntu]
    G[HDHomeRun guide service] -->|Listings| U
    U -->|Writes XMLTV over NFS| T[TrueNAS SCALE dataset]
    T -->|Scheduled import| J[Jellyfin Live TV]
```

The scheduler checks export status, XMLTV coverage and imported guide coverage
independently. If the XMLTV file contains 48 hours of listings and Jellyfin
shows only six, the discrepancy points to a possible import delay. The
Jellyfin refresh history helps narrow down the cause.

See the [reference incident](../ARCHITECTURE.md#reference-incident) for how an investigation
uses these readings, and [Jellyfin access paths](../agent/README.md#jellyfin-access-paths) for the
guide refresh and redeploy safeguards.
