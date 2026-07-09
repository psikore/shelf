## Find Windows host IP from WSL:

Also called "The Gateway"
= the Windows host side of the virtual switch 
who answers ? Windows
```bash
ip route show | grep default | awk '{print $3}'
```

whereas 
```bash
ipconfig
```
eth0 of your WSL2 Linux VM - i.e. the wsl machine 
Who answers? Linux (your distro)


## Simple demonstration of issue

Windows:
```PowerShell
python -m http.server 9000 --bind 0.0.0.0
```

WSL
```bash
nc -z -w3 127.0.0.1 9000 && echo up || echo down
down
nc -z -w3 172.22.112.1 9000 && echo up || echo down
down
nc -z -w3 172.22.112.1 9000 && echo up || echo down
Connection to 172.22.112.1 9000 port [tcp/*] succeeded!
up

nc -z -w3 172.22.116.168 9000 && echo up || echo down
down
```

ping output can tell you whether it is talking to nix or Windows Also
nix TTL 64
WIndows TTL 128

So without any changes - if you want to talk to the Windows host you can use the Windows host gateway IP

Note the server must bind wildcard, not loopback
e.g.
on wsl as listener

```bash
# In WSL — relay MUST bind wildcard, not loopback
python -m http.server 7000 --bind 0.0.0.0        # good
# python -m http.server 7000 --bind 127.0.0.1    # BAD: invisible to Windows

ss -ltn | grep 7000    # confirm: shows 0.0.0.0:7000
```


