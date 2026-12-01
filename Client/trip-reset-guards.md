# Configured trip-reset guards

PowerSupplyServerConnection accepts `trip_reset_guards=PATH`. Without an override,
it requires `trip-reset-guards.json` beside the selected `commands.h`. Install that
file with the client. The checkout's default policy retains the MN115 restriction.
Applications may supply their own site policy path.

```json
{
  "schema_version": 1,
  "blocked": [
    {
      "psu": "psu2",
      "channels": [3],
      "label": "MN115",
      "reason": "Operator reported channel cannot be controlled. Do not clear this trip."
    }
  ]
}
```

Channels are numbered 0–11. Labels and reasons are descriptive; the PSU/channel
pair selects the block. An explicit empty blocked list is a valid policy for an
installation with no restrictions (including an isolated hardware-free simulator).

The constructor validates the file before connecting. Each guard check rereads it,
including raw `WriteRead('reset_trip', channel)` dispatch. Missing/invalid policy,
invalid channels and unknown/conflicting PSU identities with active restrictions
deny resets before transport. Supply `psu_label` for localhost SSH tunnels.
Monitoring and unrelated commands retain their existing behavior after connection.
GUI callers must also check the guard before any preceding DAC-zero operation.

Changing the policy is an operational configuration change. It never issues a
hardware command itself and does not replace server/firmware interlocks.
