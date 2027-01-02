"""What each tool returns: these fields of the API's answer, and no other.

The names are the API's own. A field that the API adds is dropped until somebody
adds it here. One that is missing or of another type makes the call fail, so a
rating never comes without its reliability.

The names of the classes and the descriptions are public: an assistant reads them.
"""

from typing import Annotated, Any, Literal, get_args

from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field

from open_mcp.names import clean

# Text that other people typed. Nothing else in an answer is.
Typed = Annotated[str, AfterValidator(clean)]

RatingFormat = Literal[
    "singles", "doubles", "mixed_doubles", "doubles_men", "doubles_women"
]


class Answer(BaseModel):
    model_config = ConfigDict(
        strict=True,
        extra="ignore",
        allow_inf_nan=False,
        # Validation errors go to the log as classes only. This is a second lock.
        hide_input_in_errors=True,
    )


class Page(Answer):
    # The one field that is this server's own. `run` in tools.py fills it in.
    next_offset: int | None = Field(
        description="The offset of the next page. Null when there is no next page."
    )


class MyCode(Answer):
    player: str = Field(description="The signed-in player's OPEN Code.")
    profile_url: str = Field(description="The address of their public profile page.")


class NamedPlayer(Answer):
    code: str = Field(description="The player's OPEN Code.")
    display_name: Typed


class PlayersFound(Page):
    items: list[NamedPlayer]
    has_more: bool | None = Field(
        description="Whether more players follow, within the 200 that a search reaches. Null for a search without a region, which has one page only, and more players can match."
    )


class Player(NamedPlayer):
    city: Typed | None
    region: Typed | None


class RatingValues(Answer):
    """A rating with what it means. These belong together."""

    rating: float
    reliability: float = Field(
        description="How much the rating can be relied on, from 0 to 100."
    )
    reliability_level: str = Field(
        description="The label of the reliability: new, building, or reliable."
    )
    demonstration: bool = Field(
        description="True for a pilot rating, which is not final and can change."
    )
    official: bool = Field(
        description="True for singles and doubles. False for mixed, men's, and women's doubles, which are category stats and not official ratings."
    )
    spec_version: str = Field(
        description="The rating spec that the rating follows, such as pilot-1."
    )


class Rating(RatingValues):
    updated_at: str = Field(description="When the rating last changed.")
    matches_played: int | None = Field(
        description="How many matches the rating rests on. Null when it is not shown to the signed-in player."
    )
    last_played: str | None = Field(
        description="The date of the latest match that counted. Null when there is none, or when it is not shown to the signed-in player."
    )


def _known_formats(ratings: Any) -> Any:
    if not isinstance(ratings, dict):
        return ratings
    return {key: ratings[key] for key in get_args(RatingFormat) if key in ratings}


class PlayerRatings(Answer):
    code: str = Field(description="The player's OPEN Code.")
    demonstration: bool = Field(
        description="True while OPEN's ratings are pilot ratings."
    )
    ratings: Annotated[dict[RatingFormat, Rating], BeforeValidator(_known_formats)] = (
        Field(
            description="By rating format. A format with no rating, or one that is not shown to the signed-in player, is left out."
        )
    )


class RatingChange(RatingValues):
    rating_format: str = Field(
        description="singles, doubles, mixed_doubles, doubles_men, or doubles_women."
    )
    kind: str = Field(
        description="live_update: one match changed the rating. replay: OPEN calculated all ratings again. removed: that calculation took the rating away, and the values are the ones removed."
    )
    recorded_at: str = Field(description="When the change was recorded.")
    match: str | None = Field(
        description="The OPEN Code of the match behind a live update. Null for other changes, or when it is not shown to the signed-in player."
    )
    delta: float | None = Field(
        description="How much a live update changed the rating. Null when no change can be shown: for replay and removed, or when OPEN's way of calculating changed in between. Null does not mean that the rating stayed the same."
    )


class RatingHistory(Page):
    items: list[RatingChange]
    count: int = Field(
        description="How many changes there are on all pages. Changes in a format that is not shown to the signed-in player are left out and not counted."
    )


class Participant(Answer):
    code: str | None = Field(
        description="The player's OPEN Code. Null for a player whose Account is deleted or inactive."
    )
    display_name: Typed


class Game(Answer):
    number: int
    team_a: int = Field(description="The points of team A.")
    team_b: int = Field(description="The points of team B.")


class Match(Answer):
    code: str = Field(description="The match's OPEN Code.")
    status: str = Field(description="pending, confirmed, disputed, or voided.")
    format: str = Field(description="singles or doubles.")
    played_on: str = Field(description="The date of the match.")
    team_a: list[Participant]
    team_b: list[Participant]
    games: list[Game]


class PlayerMatches(Page):
    items: list[Match]
    count: int = Field(description="How many matches there are on all pages.")


class Club(Answer):
    club: str = Field(description="The club's OPEN Code.")
    name: Typed
    city: Typed
    region: Typed
    home_club: bool = Field(description="Whether it is the player's home club.")


class MyClubs(Answer):
    # The API sends a bare list, which an MCP answer cannot be.
    items: list[Club]
