SHELL=/bin/bash

MARKDOWNLINT ?= markdownlint

.PHONY: lint
lint:
	# mdl -r ~MD013,~MD025,~MD033,~MD034,~MD055,~MD056,~MD057 *.md
	# $(MARKDOWNLINT) --disable MD013 MD025 MD033 MD034 MD055 MD056 MD057 -- *.md
	flake8 --max-line-length 88 $$(git ls-files '*.py')
	mypy $$(git ls-files '*.py')
	pylint $$(git ls-files '*.py')

.PHONY: format
format:
	shfmt -w $(shell git ls-files \*.sh)
	isort $$(git ls-files '*.py')
	black $$(git ls-files '*.py')
	ruff format $$(git ls-files '*.py')
	ruff check --fix $$(git ls-files '*.py')


loc ?=

.PHONY: archive
archive:
	# usage: loc=. make archive
	bash etc/archive.sh "${loc}"


.PHONY: pdftext
pdftext:
	# usage: loc=. make pdftext
	bash etc/convert-pdfs.sh "${loc}"


.PHONY: unarchive
unarchive:
	# usage: loc=<path> make archive
	test "${loc}"
	bash etc/unarchive.sh "${loc}"


clean_locs ?= $(shell find . -type d -name out-xml)

.PHONY: clean
clean:
	find ${clean_locs} -name \*.xopp | xargs rm
