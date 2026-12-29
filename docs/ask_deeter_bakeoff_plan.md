# Ask Deeter offline comparison (Studio #413)

One standalone experiment beside Kiwi. No change to the model roadmap, deployed apps,
viewer, or training permissions. Another app can supply its own read-only catalog
and labeled prompts using the same router interface.

1. Compare a lexical floor, a constrained local model and a selective lexical
   router with a local specialist. Keep calibration, training and evaluation
   examples separate. Only predict names and arguments. Never execute tools.
2. Run all selected routers against identical cases, measure errors and timing,
   and produce paired Kiwi inputs locally. Generate the synthetic JSONL from
   invented examples because the public repository excludes data files.
3. Provide optional offline adapter training and a CPU dry run. Check the wire
   format, abstention, metrics, exports and training preparation in unit tests.

A GPU timing target is a measurement to make on the target machine. Shipping
this harness does not authorize training, downloading weights or enabling a router.
