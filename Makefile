# SPDX-License-Identifier: GPL-2.0-only

# the version is taken from debian/changelog; keep contrib/arch/PKGBUILD in sync
VERSION := $(shell head -n1 debian/changelog | cut -d'(' -f2 | cut -d')' -f1)

PREFIX ?= $(HOME)/.local
BINDIR ?= $(PREFIX)/bin
LIBDIR ?= $(PREFIX)/lib/moncontrol
MANDIR ?= $(PREFIX)/share/man
UNITDIR ?= $(HOME)/.config/systemd/user

PYFILES = $(wildcard moncontrol/*.py)

DISTNAME = moncontrol-$(VERSION)
BUILDDIR = build

all:

install:
	install -Dm755 bin/moncontrol $(DESTDIR)$(BINDIR)/moncontrol
	install -d $(DESTDIR)$(LIBDIR)/moncontrol
	install -m644 $(PYFILES) $(DESTDIR)$(LIBDIR)/moncontrol/
	install -Dm644 man/moncontrol.1 $(DESTDIR)$(MANDIR)/man1/moncontrol.1

install-service:
	install -d $(DESTDIR)$(UNITDIR)
	sed 's|@BINDIR@|$(BINDIR)|' contrib/moncontrol.service.in \
		> $(DESTDIR)$(UNITDIR)/moncontrol.service
	chmod 644 $(DESTDIR)$(UNITDIR)/moncontrol.service

uninstall:
	rm -f $(DESTDIR)$(BINDIR)/moncontrol
	rm -rf $(DESTDIR)$(LIBDIR)
	rm -f $(DESTDIR)$(MANDIR)/man1/moncontrol.1
	rm -f $(DESTDIR)$(UNITDIR)/moncontrol.service

# source tarball of the tracked files, as they are in the working tree
dist:
	@test -n "$(VERSION)" || { echo "cannot read version" >&2; exit 1; }
	mkdir -p $(BUILDDIR)
	git ls-files -z | tar --null -T - --transform 's|^|$(DISTNAME)/|' \
		-czf $(BUILDDIR)/$(DISTNAME).tar.gz

arch: dist
	@grep -qx 'pkgver=$(VERSION)' contrib/arch/PKGBUILD || { \
		echo "contrib/arch/PKGBUILD: pkgver is not $(VERSION)" >&2; \
		exit 1; }
	rm -rf $(BUILDDIR)/arch
	mkdir -p $(BUILDDIR)/arch
	cp contrib/arch/PKGBUILD $(BUILDDIR)/$(DISTNAME).tar.gz \
		$(BUILDDIR)/arch/
	cd $(BUILDDIR)/arch && makepkg -f $(MAKEPKGFLAGS)

deb: dist
	rm -rf $(BUILDDIR)/deb
	mkdir -p $(BUILDDIR)/deb
	tar -xzf $(BUILDDIR)/$(DISTNAME).tar.gz -C $(BUILDDIR)/deb
	cd $(BUILDDIR)/deb/$(DISTNAME) && dpkg-buildpackage -us -uc -b

clean:
	rm -rf $(BUILDDIR)

help:
	@echo 'Installation targets:'
	@echo '  install         - Install the program, its modules and the man page'
	@echo '  install-service - Install the systemd user unit'
	@echo '  uninstall       - Remove everything installed by the targets above'
	@echo ''
	@echo 'Packaging targets:'
	@echo '  dist            - Source tarball in $(BUILDDIR)/'
	@echo '  arch            - Arch Linux package (makepkg) in $(BUILDDIR)/arch/'
	@echo '  deb             - Debian package (dpkg-buildpackage) in $(BUILDDIR)/deb/'
	@echo ''
	@echo 'Other targets:'
	@echo '  clean           - Remove $(BUILDDIR)/'
	@echo '  help            - Show this help'
	@echo ''
	@echo 'Variables:'
	@echo '  PREFIX          - Installation prefix [$(PREFIX)]'
	@echo '  BINDIR          - Program directory [$(BINDIR)]'
	@echo '  LIBDIR          - Python modules directory [$(LIBDIR)]'
	@echo '  MANDIR          - Man page directory [$(MANDIR)]'
	@echo '  UNITDIR         - systemd user unit directory [$(UNITDIR)]'
	@echo '  DESTDIR         - Staging directory prepended to all paths'
	@echo '  MAKEPKGFLAGS    - Extra flags passed to makepkg by "arch"'

.PHONY: all install install-service uninstall dist arch deb clean help
