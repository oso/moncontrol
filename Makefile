# SPDX-License-Identifier: GPL-2.0-only

# substituted for @VERSION@ in debian/changelog and contrib/arch/PKGBUILD
# when building the packages
VERSION = 0.1.0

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

# source tarball of the tracked files, as they are in the working tree;
# refuse to build it while there are untracked files, which would be left
# out of it
dist:
	@untracked=$$(git ls-files --others --exclude-standard); \
	if [ -n "$$untracked" ]; then \
		echo "error: untracked files, add them or ignore them:" >&2; \
		echo "$$untracked" | sed 's/^/  /' >&2; \
		exit 1; \
	fi
	mkdir -p $(BUILDDIR)
	git ls-files -z | tar --null -T - --transform 's|^|$(DISTNAME)/|' \
		-czf $(BUILDDIR)/$(DISTNAME).tar.gz

arch: dist
	rm -rf $(BUILDDIR)/arch
	mkdir -p $(BUILDDIR)/arch
	sed 's|@VERSION@|$(VERSION)|' contrib/arch/PKGBUILD \
		> $(BUILDDIR)/arch/PKGBUILD
	cp $(BUILDDIR)/$(DISTNAME).tar.gz $(BUILDDIR)/arch/
	cd $(BUILDDIR)/arch && makepkg -f $(MAKEPKGFLAGS)

deb: dist
	rm -rf $(BUILDDIR)/deb
	mkdir -p $(BUILDDIR)/deb
	tar -xzf $(BUILDDIR)/$(DISTNAME).tar.gz -C $(BUILDDIR)/deb
	sed -i 's|@VERSION@|$(VERSION)|' \
		$(BUILDDIR)/deb/$(DISTNAME)/debian/changelog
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
	@echo '  VERSION         - Package version [$(VERSION)]'
	@echo '  PREFIX          - Installation prefix [$(PREFIX)]'
	@echo '  BINDIR          - Program directory [$(BINDIR)]'
	@echo '  LIBDIR          - Python modules directory [$(LIBDIR)]'
	@echo '  MANDIR          - Man page directory [$(MANDIR)]'
	@echo '  UNITDIR         - systemd user unit directory [$(UNITDIR)]'
	@echo '  DESTDIR         - Staging directory prepended to all paths'
	@echo '  MAKEPKGFLAGS    - Extra flags passed to makepkg by "arch"'

.PHONY: all install install-service uninstall dist arch deb clean help
