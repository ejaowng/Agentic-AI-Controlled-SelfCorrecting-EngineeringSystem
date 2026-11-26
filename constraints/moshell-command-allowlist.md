# Moshell Command Allowlist (Command Security Validator)

This file is the deterministic security policy the **Command Security Validator**
(`validation/validate_cmd_security.py`) enforces on every command the Test Coder generates,
**before** it is executed. It is an **allowlist**, not a blacklist: any command whose verb is not
explicitly listed under READ or CONTROLLED_MODIFY is **rejected** (unknown command ⇒ reject).

> Guiding principle: **"Unknown command = reject or require explicit approval."**
> Never: *"If it doesn't look dangerous, allow it."*

The validator parses this file (the fenced YAML-ish blocks below) at runtime. Keep the block
markers and one token per line so the parser stays simple and deterministic.

## READ (always allowed — no state change)

```allow-read
get
lget
hget
st
lst
str
pget
```

`lt` is a mode/scope command (e.g. `lt all`) required before `get` on CRGNB. It is allowed as a
read-class command:

```allow-read
lt
```

## CONTROLLED_MODIFY (allowed, but MO-scope + parameter-scope checked)

```allow-modify
set
```

A `set` is only approved if, in addition to being on this list:
- every affected MO is present in `allowed_mos.json` with `MODIFY` permitted for its role, and
- the parameter is allowed for that MO and the value is within the declared bounds, and
- no role constraint is violated (e.g. a PCell must never be barred).

## PROHIBITED (always rejected — destructive or out of scope)

```deny
delete
cr
acc
bl
deb
restart
reboot
shutdown
format
kill
pkill
mvor
del
```

## Dangerous OS / shell tokens (rejected anywhere in the command)

These substrings are rejected regardless of the moshell verb, because they enable destructive OS
actions or command chaining/redirection that could exfiltrate or destroy data:

```deny-substring
rm 
rm -rf
sudo
chmod
chown
mkfs
dd 
:(){
&&
||
;
`
$(
>
>>
|
```

## Credential / secret tokens (rejected anywhere in the command)

A command must never carry a credential or expand a secret:

```deny-credential
$MOSHELL_PASSWORD
$RDT_PASSWORD
MOSHELL_PASSWORD
RDT_PASSWORD
password=
passwd=
pwd=
token=
secret=
Authorization:
```

## Notes

- The pipe (`|`) is listed as dangerous because the Coder emits **one moshell command at a time**;
  it does not need shell pipelines. Piping a `.mos` file into moshell is done by the executor
  harness, not by a Coder-emitted command, so a `|` inside a Coder command is treated as a
  chaining attempt and rejected.
- If a genuinely new but safe verb is needed, add it here explicitly under READ or
  CONTROLLED_MODIFY. Do not weaken the validator to "allow unknown verbs".
