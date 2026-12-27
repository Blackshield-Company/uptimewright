.PHONY: test dist

test:
	python3 -m unittest discover -s tests -v

dist:
	rm -rf uptimewright/__pycache__ tests/__pycache__ dist
	mkdir -p dist
	python3 -m zipfile -c dist/uptimewright-1.1.0.zip uptimewright tests examples README.md LICENSE CHANGELOG.md pyproject.toml Makefile .gitignore .github
