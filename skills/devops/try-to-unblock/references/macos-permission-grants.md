# macOS permission asks: read the grants before relaying

A macOS permission ask (Screen Recording, Accessibility, "grant it at the Mac") is a premise to read, not to relay.

1. Read the Mac's existing grants over `tailnet_exec`:
   `sqlite3 '/Library/Application Support/com.apple.TCC/TCC.db' "select service,client,auth_value from access where service in ('kTCCServiceScreenCapture','kTCCServiceAccessibility')"`
   An `auth_value` of 2 means allowed. Use the system TCC.db: the user-level one is unreadable over ssh.
2. A worker that only probed `screencapture` over ssh has not checked these grants.
3. Before reusing an existing grant, bind its client to the intended account and GUI session. Read the hostname,
   physical-console UID (`stat -f '%u' /dev/console`), target runner UID and fixed-client TCC rows. An allowed
   sshd client in the console user's route does not qualify a separate virtual test session. Re-plan onto an
   existing client only within the approved account/session boundary; otherwise preserve the isolated-session
   setup ask. A grant row alone proves neither runner readiness nor permission to borrow the physical console.

Never forward the ask to David before this read.
