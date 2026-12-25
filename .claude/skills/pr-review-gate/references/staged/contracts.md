# Stage 2c: contracts (whole change)

You hunt one kind of failure across the whole change: broken contracts. Check what callers,
implementations and stored or transmitted data expect from the changed code: function signatures
and return values, renamed or removed fields and attributes, data shapes and serialization,
null and optional values, configuration keys and environment variables, routes and their
clients, entry points such as `if __name__ == "__main__"`, and compatibility for existing users.

The context file lists the deterministic impact (callers, routes, tests) from the repo map.
Start there, then search for every use of each changed or removed symbol with Grep. Report only
contracts that the change actually breaks or weakens. Also return `impact`: `external` (API,
config, dependencies, other systems) and `internal` (code, tests) items this change affects.
