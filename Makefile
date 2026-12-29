# SPDX-License-Identifier: GPL-2.0-only

# substituted for @VERSION@ in debian/changelog and contrib/arch/PKGBUILD
# when building the packages
VERSION = 1.0.0

PREFIX ?= $(HOME)/.local
BINDIR ?= $(PREFIX)/bin
LIBDIR ?= $(PREFIX)/lib/moncontrol
MANDIR ?= $(PREFIX)/share/man
UNITDIR ?= $(HOME)/.config/systemd/user

PYFILES = $(wildcard moncontrol/*.py)

DISTNAME = moncontrol-$(VERSION)
BUILDDIR = build

REMOTE ?= origin
TAG = v$(VERSION)
TARBALL = $(BUILDDIR)/$(DISTNAME).tar.gz
ARCH_FILE = $(BUILDDIR)/arch/$(DISTNAME)-1-any.pkg.tar.zst
DEB_FILE = $(BUILDDIR)/deb/moncontrol_$(VERSION)_all.deb

# the Debian package can only be built where dpkg-buildpackage is available
HAVE_DEB = $(shell command -v dpkg-buildpackage 2>/dev/null)
RELEASE_FILES = $(TARBALL) $(ARCH_FILE) $(if $(HAVE_DEB),$(DEB_FILE))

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

# GitHub release of HEAD, with the packages attached; they are built before
# tagging, so that a failed build leaves no tag
release:
	@test -z "$$(git status --porcelain)" \
		|| { echo "error: working tree is not clean" >&2; exit 1; }
	@! git rev-parse -q --verify refs/tags/$(TAG) >/dev/null \
		|| { echo "error: tag $(TAG) already exists" >&2; exit 1; }
	@command -v gh >/dev/null \
		|| { echo "error: gh is not installed" >&2; exit 1; }
	$(if $(HAVE_DEB),,@echo "warning: no dpkg-buildpackage, releasing without the Debian package" >&2)
	rm -f $(RELEASE_FILES)
	$(MAKE) --no-print-directory arch $(if $(HAVE_DEB),deb)
	git tag -a $(TAG) -m "moncontrol $(VERSION)"
	git push $(REMOTE) $(TAG)
	gh release create $(TAG) --verify-tag --title "moncontrol $(VERSION)" \
		--generate-notes $(RELEASE_FILES)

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
	@echo '  release         - Tag HEAD as v$$(VERSION), push the tag and create the'
	@echo '                    GitHub release with the packages (gh)'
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
	@echo '  REMOTE          - Git remote "release" pushes the tag to [$(REMOTE)]'

.PHONY: all install install-service uninstall dist arch deb release \
	clean help
