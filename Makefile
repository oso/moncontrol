PREFIX ?= $(HOME)/.local
BINDIR ?= $(PREFIX)/bin
LIBDIR ?= $(PREFIX)/lib/moncontrol
UNITDIR ?= $(HOME)/.config/systemd/user

PYFILES = $(wildcard moncontrol/*.py)

install:
	install -Dm755 bin/moncontrol $(DESTDIR)$(BINDIR)/moncontrol
	install -d $(DESTDIR)$(LIBDIR)/moncontrol
	install -m644 $(PYFILES) $(DESTDIR)$(LIBDIR)/moncontrol/

install-service:
	install -Dm644 contrib/moncontrol.service \
		$(DESTDIR)$(UNITDIR)/moncontrol.service

uninstall:
	rm -f $(DESTDIR)$(BINDIR)/moncontrol
	rm -rf $(DESTDIR)$(LIBDIR)
	rm -f $(DESTDIR)$(UNITDIR)/moncontrol.service

.PHONY: install install-service uninstall
