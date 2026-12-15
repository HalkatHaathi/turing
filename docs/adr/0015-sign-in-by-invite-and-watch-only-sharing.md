# People get in by invite, and an invite only lets someone watch

There is no administrator. A person signs in with GitHub and may enter for the first time only if a teammate has invited their email, or they are one of the few emails set up in config. An **Invite** lets the invited person watch all of the inviter's **Tasks**; it is one-way, not passed on, and gives no control: only a Task's **Owner** steers it or opens its **Sandbox**. We chose this so a small team can grow person by person without anyone holding the keys, while a stranger with a GitHub account cannot use the **Host**.

## Considered Options

One Operator who keeps a single invite list was simpler to build but makes one person the bottleneck. An open sign-in with nothing to stop strangers would let anyone run Sandboxes on the Host with their own repositories.

## Consequences

Invites do not take away anyone's account: once signed in, a person stays a **Teammate** even if every invite to them is removed; only the sharing ends. Everyone who can enter can spend the **Host**'s compute, so each invite is a trust decision by the inviter.
