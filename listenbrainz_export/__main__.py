import json
import os
import sys
from zipfile import BadZipFile

import click
import requests

from .archive import request_archive
from .export import request_listens, request_playing_now


@click.group()
def main() -> None:
    pass


@main.command()
@click.argument("LISTENBRAINZ_USERNAME")
def playing_now(listenbrainz_username: str) -> None:
    """
    Downloads your currently playing track from listenbrainz
    """
    data = request_playing_now(username=listenbrainz_username)
    click.echo(json.dumps(data))
    exit(0 if len(data) else 1)


@main.command()
@click.option(
    "-p",
    "--pages",
    type=int,
    default=None,
    help="Request these many pages of your history",
)
@click.option(
    "--days",
    type=int,
    default=None,
    help="Request listens no older than this many days",
)
@click.argument("LISTENBRAINZ_USERNAME")
def export(pages: int | None, days: int | None, listenbrainz_username: str) -> None:
    """
    Downloads all scrobbles for your listenbrainz account
    """
    click.echo(
        json.dumps(
            request_listens(username=listenbrainz_username, pages=pages, days=days)
        )
    )


@main.command()
@click.option("--start-time", type=int, help="First UNIX timestamp (inclusive).")
@click.option("--end-time", type=int, help="Last UNIX timestamp (inclusive).")
@click.option("--fresh", is_flag=True, help="Ignore completed exports.")
def archive(start_time: int | None, end_time: int | None, fresh: bool) -> None:
    """Export your own history using the token in LB_TOKEN."""
    token = os.environ.get("LB_TOKEN", "").strip()
    if not token or not token.isascii() or not token.isprintable() or " " in token:
        raise click.ClickException("Set LB_TOKEN to your ListenBrainz user token.")
    try:
        listens = request_archive(token, start_time=start_time, end_time=end_time, fresh=fresh)
        first = next(listens, None)
        if first is None:
            click.echo("[]")
            return
        sys.stdout.write("[" + json.dumps(first))
        for listen in listens:
            sys.stdout.write("," + json.dumps(listen))
        click.echo("]")
    except (requests.RequestException, BadZipFile, KeyError, ValueError) as error:
        raise click.ClickException(str(error)) from error


if __name__ == "__main__":
    main(prog_name="listenbrainz_export")
