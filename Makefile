PREFIX ?= $(HOME)/.local
BINDIR ?= $(PREFIX)/bin

install:
	install -Dm755 moncontrol $(DESTDIR)$(BINDIR)/moncontrol

uninstall:
	rm -f $(DESTDIR)$(BINDIR)/moncontrol

.PHONY: install uninstall
