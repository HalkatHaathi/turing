# A Connector is shared by the team using one person's login

A Connector belongs to a repository, and every Teammate's Task on that repository acts with the login of the person who connected it. We chose this so a Connector is set up once for the team.

## Considered Options

Each person signing in separately keeps actions attributable to whoever caused them, but every Teammate would have to set up every Connector.

## Consequences

A Teammate's Task can read or change outside systems as the person who connected, and the outside system records it as them. So the person is warned when connecting, every tool needs the Task creator's approval unless that person has allowed it, and each call is recorded with both names.
