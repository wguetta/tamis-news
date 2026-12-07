import os
import html
import re
import smtplib

from email.message import EmailMessage


def smtp_settings() -> dict:
    return {
        "host": os.environ["SMTP_HOST"],
        "port": int(os.environ["SMTP_PORT"]),
        "username": os.environ["SMTP_USERNAME"],
        "password": os.environ["SMTP_PASSWORD"],
        "from_email": os.environ["FROM_EMAIL"],
    }


# ============================================================
# HTML HELPERS
# ============================================================

def escape(text):
    """Safely escape text before putting it into HTML."""
    return html.escape(str(text))


def render_story(story, number=None):
    """
    Render one story.

    Expected format:
    {
        "title": "...",
        "details": "..."
    }
    """

    number_html = ""

    if number is not None:
        number_html = f"""
        <div class="story-number">
            {number}
        </div>
        """

    return f"""
    <tr>
        <td class="story">

            {number_html}

            <div class="story-content">

                <div class="story-title">
                    {escape(story["title"])}
                </div>

                <div class="story-details">
                    {escape(story["details"])}
                </div>

            </div>

        </td>
    </tr>
    """


# ============================================================
# MAIN SECTION MARKDOWN
# ============================================================

_BOLD = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_ITALIC = re.compile(
    r"(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])|(?<![\w])_(?!\s)(.+?)(?<!\s)_(?![\w])"
)


def _inline_markdown(text: str) -> str:
    """Escape the text, then turn bold and italic markers into tags."""
    safe = escape(text)

    def bold(match):
        return '<b style="font-weight:700;">' + (match.group(1) or match.group(2)) + "</b>"

    def italic(match):
        return '<i style="font-style:italic;">' + (match.group(1) or match.group(2)) + "</i>"

    return _ITALIC.sub(italic, _BOLD.sub(bold, safe))


def _strip_markdown_fence(text: str) -> str:
    stripped = text.strip()
    if not stripped.startswith("```"):
        return text
    lines = stripped.split("\n")
    if len(lines) >= 2 and lines[-1].strip().startswith("```"):
        return "\n".join(lines[1:-1])
    return text


def markdown_to_email_html(source: str) -> str:
    """Render the main-section Markdown as HTML that email clients display."""
    lines = _strip_markdown_fence(str(source or "")).replace("\r\n", "\n").split("\n")
    blocks = []
    paragraph = []
    bullets = []
    numbers = []

    def flush_paragraph():
        nonlocal paragraph
        if paragraph:
            blocks.append(("p", " ".join(paragraph)))
            paragraph = []

    def flush_bullets():
        nonlocal bullets
        if bullets:
            blocks.append(("ul", bullets))
            bullets = []

    def flush_numbers():
        nonlocal numbers
        if numbers:
            blocks.append(("ol", numbers))
            numbers = []

    def flush_lists():
        flush_bullets()
        flush_numbers()

    for raw in lines:
        line = raw.strip()
        if not line or line in {"---", "***", "___"}:
            flush_paragraph()
            flush_lists()
            continue
        heading = re.match(r"^(#{1,3})\s+(.*)$", line)
        if heading:
            flush_paragraph()
            flush_lists()
            level = "h2" if len(heading.group(1)) < 3 else "h3"
            blocks.append((level, heading.group(2)))
            continue
        bullet = re.match(r"^[-*]\s+(.*)$", line)
        if bullet:
            flush_paragraph()
            flush_numbers()
            bullets.append(bullet.group(1))
            continue
        number = re.match(r"^\d+[.)]\s+(.*)$", line)
        if number:
            flush_paragraph()
            flush_bullets()
            numbers.append(number.group(1))
            continue
        flush_lists()
        paragraph.append(line)
    flush_paragraph()
    flush_lists()

    parts = []
    for kind, content in blocks:
        if kind == "p":
            parts.append(f'<p style="margin:0 0 14px 0;">{_inline_markdown(content)}</p>')
        elif kind == "h2":
            parts.append(
                '<h2 style="margin:22px 0 10px 0;font-size:20px;line-height:1.25;font-weight:800;">'
                f"{_inline_markdown(content)}</h2>"
            )
        elif kind == "h3":
            parts.append(
                '<h3 style="margin:18px 0 8px 0;font-size:17px;line-height:1.3;font-weight:800;">'
                f"{_inline_markdown(content)}</h3>"
            )
        else:
            tag = "ul" if kind == "ul" else "ol"
            items = "".join(
                f'<li style="margin:0 0 8px 0;">{_inline_markdown(item)}</li>' for item in content
            )
            parts.append(
                f'<{tag} style="margin:0 0 14px 0;padding-left:22px;">{items}</{tag}>'
            )
    return "\n".join(parts)


def markdown_to_plain(source: str) -> str:
    """Plain-text fallback with the Markdown markers removed."""
    lines = []
    for raw in _strip_markdown_fence(str(source or "")).replace("\r\n", "\n").split("\n"):
        line = raw.strip()
        bullet = re.match(r"^[-*]\s+(.*)$", line)
        number = re.match(r"^(\d+[.)])\s+(.*)$", line)
        heading = re.match(r"^#{1,3}\s+(.*)$", line)
        if bullet:
            line = "• " + bullet.group(1)
        elif number:
            line = f"{number.group(1)} {number.group(2)}"
        elif heading:
            line = heading.group(1)
        line = _BOLD.sub(lambda match: match.group(1) or match.group(2), line)
        line = _ITALIC.sub(lambda match: match.group(1) or match.group(2), line)
        lines.append(line)
    return "\n".join(lines).strip()


# ============================================================
# NEWSLETTER HTML
# ============================================================

def generate_newsletter_html(newsletter):
    """
    Generate the complete HTML newsletter.

    Expected structure:

    newsletter = {
        "main": {
            "title": "...",
            "body": "..."
        },

        "headlines": [
            {
                "title": "...",
                "details": "..."
            },
            ...
        ],

        "stories_to_watch": [
            {
                "title": "...",
                "details": "..."
            },
            ...
        ]
    }
    """

    # --------------------------------------------------------
    # Main section
    # --------------------------------------------------------

    main = newsletter["main"]

    main_html = f"""
    <div class="main-title">
        {escape(main["title"])}
    </div>

    <div class="main-body">
        {markdown_to_email_html(main["body"])}
    </div>
    """

    # --------------------------------------------------------
    # Headlines
    # --------------------------------------------------------

    headlines = newsletter["headlines"]

    if len(headlines) != 3:
        raise ValueError(
            "The headlines section must contain exactly 3 headlines."
        )

    headlines_html = ""

    for i, headline in enumerate(headlines, start=1):
        headlines_html += render_story(
            headline,
            number=i
        )

    # --------------------------------------------------------
    # Stories to watch
    # --------------------------------------------------------

    stories_to_watch = newsletter["stories_to_watch"]

    if len(stories_to_watch) != 3:
        raise ValueError(
            "The stories_to_watch section must contain exactly 3 stories."
        )

    stories_html = ""

    for i, story in enumerate(stories_to_watch, start=1):
        stories_html += render_story(
            story,
            number=i
        )

    # --------------------------------------------------------
    # Complete HTML
    # --------------------------------------------------------

    return f"""
<!DOCTYPE html>

<html>

<head>

    <meta charset="UTF-8">

    <meta name="viewport"
          content="width=device-width, initial-scale=1.0">

    <!-- Tell email clients that both modes are supported -->
    <meta name="color-scheme"
          content="light dark">

    <meta name="supported-color-schemes"
          content="light dark">

    <style>

        /* ====================================================
           COLOR VARIABLES
           ==================================================== */

        :root {{
            color-scheme: light dark;
        }}


        /* ====================================================
           BASE
           ==================================================== */

        body {{
            margin: 0;
            padding: 0;
            width: 100%;
            background-color: #f4f1ea;
            color: #111111;
            font-family:
                Arial,
                Helvetica,
                sans-serif;
        }}

        table {{
            border-spacing: 0;
        }}

        td {{
            padding: 0;
        }}


        /* ====================================================
           MAIN CONTAINER
           ==================================================== */

        .outer-container {{
            width: 100%;
            background-color: #f4f1ea;
        }}

        .newsletter {{
            width: 620px;
            max-width: 620px;
            background-color: #ffffff;
        }}


        /* ====================================================
           TOP ACCENT
           ==================================================== */

        .accent {{
            height: 7px;
            background-color: #ff5a36;
            font-size: 0;
            line-height: 0;
        }}


        /* ====================================================
           MAIN SECTION
           ==================================================== */

        .main-section {{
            padding: 35px 38px 38px 38px;
        }}

        .main-label {{
            font-size: 12px;
            line-height: 1.2;
            font-weight: 800;
            letter-spacing: 1.5px;
            text-transform: uppercase;
            color: #ff5a36;
            margin-bottom: 10px;
        }}

        .main-title {{
            font-size: 34px;
            line-height: 1.08;
            font-weight: 900;
            color: #111111;
            margin-bottom: 18px;
        }}

        .main-body {{
            font-size: 17px;
            line-height: 1.6;
            color: #444444;
        }}

        .main-body h2,
        .main-body h3 {{
            color: #111111;
        }}

        .main-body b,
        .main-body strong {{
            font-weight: 800;
        }}

        .main-body i,
        .main-body em {{
            font-style: italic;
        }}


        /* ====================================================
           SECTION HEADERS
           ==================================================== */

        .section {{
            padding: 0 38px 38px 38px;
        }}

        .section-header {{
            border-top: 3px solid #111111;
            padding-top: 14px;
            margin-bottom: 22px;
        }}

        .section-title {{
            font-size: 22px;
            line-height: 1.2;
            font-weight: 900;
            text-transform: uppercase;
            letter-spacing: 0.5px;
            color: #111111;
        }}


        /* ====================================================
           STORIES
           ==================================================== */

        .story {{
            padding: 0 0 22px 0;
            border-bottom: 1px solid #dddddd;
        }}

        .story-number {{
            float: left;
            width: 30px;
            height: 30px;
            margin-right: 13px;

            background-color: #111111;
            color: #ffffff;

            font-size: 14px;
            line-height: 30px;
            font-weight: 800;
            text-align: center;
        }}

        .story-content {{
            overflow: hidden;
        }}

        .story-title {{
            font-size: 19px;
            line-height: 1.3;
            font-weight: 800;
            color: #111111;
            margin-bottom: 6px;
        }}

        .story-details {{
            font-size: 15px;
            line-height: 1.55;
            color: #555555;
        }}


        /* ====================================================
           SPACING BETWEEN STORIES
           ==================================================== */

        .story-spacer {{
            height: 20px;
        }}


        /* ====================================================
           FOOTER
           ==================================================== */

        .footer {{
            padding: 24px 38px;
            background-color: #111111;
        }}

        .footer-text {{
            font-size: 12px;
            line-height: 1.5;
            color: #aaaaaa;
        }}


        /* ====================================================
           MOBILE
           ==================================================== */

        @media only screen and (max-width: 650px) {{

            .newsletter {{
                width: 100% !important;
                max-width: 100% !important;
            }}

            .main-section {{
                padding: 28px 24px 32px 24px !important;
            }}

            .section {{
                padding-left: 24px !important;
                padding-right: 24px !important;
            }}

            .main-title {{
                font-size: 29px !important;
            }}

            .main-body {{
                font-size: 16px !important;
            }}

            .story-title {{
                font-size: 18px !important;
            }}

        }}


        /* ====================================================
           DARK MODE
           ==================================================== */

        @media (prefers-color-scheme: dark) {{

            body {{
                background-color: #171717 !important;
                color: #eeeeee !important;
            }}

            .outer-container {{
                background-color: #171717 !important;
            }}

            .newsletter {{
                background-color: #242424 !important;
            }}

            .main-title,
            .section-title,
            .story-title {{
                color: #f5f5f5 !important;
            }}

            .main-body,
            .main-body h2,
            .main-body h3,
            .story-details {{
                color: #cccccc !important;
            }}

            .section-header {{
                border-color: #eeeeee !important;
            }}

            .story {{
                border-color: #444444 !important;
            }}

            .story-number {{
                background-color: #eeeeee !important;
                color: #111111 !important;
            }}

        }}

    </style>

</head>


<body>

<table
    class="outer-container"
    width="100%"
    cellpadding="0"
    cellspacing="0"
    border="0"
>

    <tr>

        <td align="center" style="padding: 30px 12px;">

            <table
                class="newsletter"
                width="620"
                cellpadding="0"
                cellspacing="0"
                border="0"
            >

                <!-- =========================================
                     TOP ACCENT
                     ========================================= -->

                <tr>
                    <td class="accent"></td>
                </tr>


                <!-- =========================================
                     MAIN SECTION
                     ========================================= -->

                <tr>

                    <td class="main-section">

                        <div class="main-label">
                            THE BIG PICTURE
                        </div>

                        {main_html}

                    </td>

                </tr>


                <!-- =========================================
                     HEADLINES
                     ========================================= -->

                <tr>

                    <td class="section">

                        <div class="section-header">

                            <div class="section-title">
                                Headlines
                            </div>

                        </div>


                        <table
                            width="100%"
                            cellpadding="0"
                            cellspacing="0"
                            border="0"
                        >

                            {headlines_html}

                        </table>

                    </td>

                </tr>


                <!-- =========================================
                     STORIES TO WATCH
                     ========================================= -->

                <tr>

                    <td class="section">

                        <div class="section-header">

                            <div class="section-title">
                                Stories to Watch
                            </div>

                        </div>


                        <table
                            width="100%"
                            cellpadding="0"
                            cellspacing="0"
                            border="0"
                        >

                            {stories_html}

                        </table>

                    </td>

                </tr>


                <!-- =========================================
                     FOOTER
                     ========================================= -->

                <tr>

                    <td class="footer">

                        <div class="footer-text">
                            Your personalized daily news briefing.
                        </div>

                    </td>

                </tr>

            </table>

        </td>

    </tr>

</table>

</body>

</html>
"""


# ============================================================
# PLAIN TEXT VERSION
# ============================================================

def generate_plain_text(newsletter):
    """
    Generate a plain-text fallback version of the newsletter.
    """

    lines = []

    # Main
    lines.append("THE BIG PICTURE")
    lines.append("")
    lines.append(newsletter["main"]["title"])
    lines.append("")
    lines.append(markdown_to_plain(newsletter["main"]["body"]))
    lines.append("")

    # Headlines
    lines.append("====================")
    lines.append("HEADLINES")
    lines.append("====================")
    lines.append("")

    for i, headline in enumerate(
        newsletter["headlines"],
        start=1
    ):
        lines.append(
            f"{i}. {headline['title']}"
        )
        lines.append(
            headline["details"]
        )
        lines.append("")

    # Stories to watch
    lines.append("====================")
    lines.append("STORIES TO WATCH")
    lines.append("====================")
    lines.append("")

    for i, story in enumerate(
        newsletter["stories_to_watch"],
        start=1
    ):
        lines.append(
            f"{i}. {story['title']}"
        )
        lines.append(
            story["details"]
        )
        lines.append("")

    return "\n".join(lines)


# ============================================================
# SEND EMAIL
# ============================================================

def send_newsletter(
    recipient,
    subject,
    newsletter
):
    """
    Generate and send the newsletter through Gmail SMTP.
    """

    html_content = generate_newsletter_html(newsletter)
    plain_text = generate_plain_text(newsletter)

    smtp = smtp_settings()
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = smtp["from_email"]
    message["To"] = recipient
    message.set_content(plain_text, charset="utf-8")
    message.add_alternative(html_content, subtype="html", charset="utf-8")

    with smtplib.SMTP(
        smtp["host"],
        smtp["port"]
    ) as server:

        server.starttls()

        server.login(
            smtp["username"],
            smtp["password"]
        )

        server.send_message(message)

    print(
        f"Newsletter successfully sent to {recipient}"
    )


def email_payload(newsletter: dict) -> dict:
    """Map a written newsletter onto the email template fields."""
    return {
        "main": {
            "title": newsletter["main_section"]["title"],
            "body": newsletter["main_section"]["body"],
        },
        "headlines": [
            {"title": item["headline"], "details": item["details"]}
            for item in newsletter["headlines"]["headlines"]
        ],
        "stories_to_watch": [
            {"title": item["headline"], "details": item["watch_for"]}
            for item in newsletter["stories_to_watch"]["stories_to_watch"]
        ],
    }


def send_reader_newsletter(newsletter: dict, subject: str = "Your Daily Briefing") -> None:
    send_newsletter(
        recipient=newsletter["email"],
        subject=subject,
        newsletter=email_payload(newsletter),
    )


