# Test guidance

Author deterministic tests under `unit`, `integration`, `replay`, `gui`, or
`packaging`; these are independent suite roots. Distinguish replay evidence from
native Windows GUI/package evidence and live simulator coverage. Exercise
negative paths and absence behavior. Keep fixtures synthetic unless licensed
redistribution is documented. Authoring policy regression fixtures belong in
`tests/contracts/`.
