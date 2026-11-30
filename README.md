# Haystack File System

## Overview
A distributed object storage system inspired by Facebook's Haystack architecture, designed to store and efficiently retrieve photo objects using separate storage and directory services.

## Project Requirements

- Implement two separate object stores:
  - **Photo Store:** Stores and serves image files.
  - **Directory Store:** Stores and manages object metadata and references.
- Implement an in-memory cache for each store.
- Use a web proxy as the front end for incoming client requests.
- Support efficient object retrieval through caching.
- Deploy the system across at least **two networked computers**.
- Ensure communication between distributed components over the network.

## Suggested Technologies

| Component | Suggested Tools |
|---|---|
| Web Proxy | NGINX |
| In-Memory Cache | Redis / Memcached |
| Directory Database | MongoDB / Cassandra |
| Photo Storage | File System / Object Storage |

*Alternative technologies are allowed.*

## Deployment Requirements

- The system must run as a genuine distributed system.
- At least two networked computers must be used for the demonstration.
- Required service ports must be accessible between machines.



Implementation files and documentation will be added as the project progresses.
