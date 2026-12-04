# The service and its Sandboxes run on a local Host, using Docker

There is no budget for hosted infrastructure, so the service runs on a team member's own computer, teammates reach it over Tailscale, and each Sandbox is a Docker container on that computer. This costs nothing and needs no outside account. A cloud-hosted service is deferred until before production, if needed at all.

## Considered Options

We first chose Modal for its free monthly credit and dropped it before it ever ran, preferring no outside account or usage limit.

## Consequences

A container is weaker isolation than a separate machine, and Sandboxes compete for the Host's memory and processor. Open network access would also expose services on the Host and its local network, so each Sandbox gets firewall rules that allow the internet and reject private address ranges; a Host with a public IPv4 address would need that address added.
