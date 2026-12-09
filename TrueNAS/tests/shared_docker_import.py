"""Disposable CI: assert offline PCC imports leave an unrelated project intact."""
import os
from pathlib import Path
import subprocess
import sys
from uuid import uuid4

from plexconfigcontrol.image_bundle import ARCHIVE, docker, imported_images, manifest


def snapshot(project):
    return [docker(*args) for args in (
        ('container', 'inspect', project), ('volume', 'inspect', project),
        ('network', 'inspect', project), ('image', 'inspect', project),
    )]


def main(images):
    if os.environ.get('GITHUB_ACTIONS') != 'true' or Path('/mnt/.ix-apps').exists():
        raise SystemExit('Run on a disposable GitHub Actions Docker runner')
    record = manifest(images / 'images.json')
    project = 'pcc-foreign-' + uuid4().hex
    tags = ('plexconfigcontrol:pcc-test', 'plexconfigcontrol-worker:pcc-test')
    docker('pull', 'alpine:3.22')
    docker('tag', 'alpine:3.22', project)
    docker('volume', 'create', project)
    docker('network', 'create', project)
    try:
        docker('create', '--name', project, '--network', project,
               '--mount', f'source={project},target=/fixture', project,
               'sh', '-c', 'printf retained > /fixture/sentinel; exec sleep 300')
        docker('start', project)
        assert docker('exec', project, 'cat', '/fixture/sentinel') == 'retained'
        before = snapshot(project)
        # Build time and GC metadata can change independently, so compare the
        # identities rather than transient last-used/reclaimable values.
        def buildkit():
            cache = docker('buildx', 'du', '--format', '{{.ID}}').split()
            history = docker('buildx', 'history', 'ls', '--format', '{{.Ref}}').split()
            return sorted(cache), sorted(history)

        first = buildkit()
        for ref in record['images']:
            docker('image', 'rm', ref)
        imported_images(images / ARCHIVE, tags, record)
        for tag in tags:
            docker('image', 'rm', tag)
        assert snapshot(project) == before
        assert docker('exec', project, 'cat', '/fixture/sentinel') == 'retained'
        assert buildkit() == first
    finally:
        for args in (('rm', '-f', project), ('volume', 'rm', project), ('network', 'rm', project),
                     ('image', 'rm', project)):
            subprocess.run(['docker', *args], check=False)


if __name__ == '__main__':
    main(Path(sys.argv[1]))
