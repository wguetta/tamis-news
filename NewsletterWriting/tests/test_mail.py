from editorial.mail import email_payload, generate_newsletter_html, markdown_to_email_html


def test_email_payload_maps_written_sections():
    newsletter = {
        "email": "alex.morgan@example.com",
        "main_section": {"title": "Main", "body": "Body"},
        "headlines": {
            "headlines": [
                {"headline": "H1", "details": "d1"},
                {"headline": "H2", "details": "d2"},
                {"headline": "H3", "details": "d3"},
            ]
        },
        "stories_to_watch": {
            "stories_to_watch": [
                {"headline": "S1", "watch_for": "w1", "details": "ignore"},
                {"headline": "S2", "watch_for": "w2", "details": "ignore"},
                {"headline": "S3", "watch_for": "w3", "details": "ignore"},
            ]
        },
    }

    payload = email_payload(newsletter)

    assert payload["main"] == {"title": "Main", "body": "Body"}
    assert payload["headlines"] == [
        {"title": "H1", "details": "d1"},
        {"title": "H2", "details": "d2"},
        {"title": "H3", "details": "d3"},
    ]
    assert payload["stories_to_watch"][0] == {"title": "S1", "details": "w1"}


def test_main_section_markdown_is_rendered_in_the_email():
    html = markdown_to_email_html(
        "Lead with **Nvidia** and *exports*.\n\n"
        "- **Controls:** tighter rules\n"
        "- A second point\n\n"
        "## What to watch\n\n"
        "Close with _one_ indicator.\n"
    )
    assert "<b" in html and ">Nvidia</b>" in html
    assert "<i" in html and ">exports</i>" in html
    assert ">Controls:</b>" in html
    assert "<ul" in html and "<li" in html
    assert "<h2" in html
    assert ">one</i>" in html

    injected = markdown_to_email_html("**<script>alert(1)</script>**")
    assert "<script>" not in injected
    assert "&lt;script&gt;" in injected

    newsletter = {
        "main": {"title": "Main", "body": "A **bold** point.\n\n- First item"},
        "headlines": [
            {"title": "H1", "details": "d1"},
            {"title": "H2", "details": "d2"},
            {"title": "H3", "details": "d3"},
        ],
        "stories_to_watch": [
            {"title": "S1", "details": "w1"},
            {"title": "S2", "details": "w2"},
            {"title": "S3", "details": "w3"},
        ],
    }
    message = generate_newsletter_html(newsletter)
    assert ">bold</b>" in message
    assert "&lt;b" not in message
    assert "**" not in message[message.find("main-body") :]
