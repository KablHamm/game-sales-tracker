# Game Sales Tracker

Tracks your wishlist games on **Steam, GOG and Xbox / Microsoft Store**. It shows a **Windows notification**
when a game drops to the price you set or below.

## Using it

1. Double-click **`Game Sales Tracker.bat`**. The tracker opens in your browser at http://localhost:8765.
2. **Steam:** paste your profile link under *Import your Steam wishlist*. Your profile's *Game details*
   must be set to Public. Run the import again any time to pick up newly wishlisted games.
3. **GOG / Xbox:** these stores only show wishlists when you're signed in, so add those games with the search box.
   Type a name or paste the game's store link.
4. Enter a target price on each game ("Alert me at or below"). Games with no target never alert.
5. Leave **Background checks** on. Windows then checks prices every few hours (and a few minutes after you log in),
   even when the tracker page is closed.

### Phone notifications

Under **Notifications**, tick **Phone (free ntfy app)**. Then:

1. Install the **ntfy** app on [Android](https://play.google.com/store/apps/details?id=io.heckel.ntfy)
   or [iPhone](https://apps.apple.com/app/ntfy/id1625396347). It's free and needs no account.
2. In the app, tap **+** and enter the topic name shown on the page. On Android you can scan the QR code instead.
3. Click **Test on my phone**.

Alerts go through the public ntfy.sh server. Your topic name is long and random, so it works like a password.
Don't share it. The alerts only contain the game's name and price.
Phone alerts are sent by the background check, so your PC needs to be on, not asleep, for them to arrive.

Clicking a notification opens the game's store page, on your PC or your phone.
Each game notifies you **once** per deal. You get another alert only if the price drops further, or if it goes
back above your target and drops again.

## Details

- Prices use the region set at the top of the page (UK / £ by default).
- Xbox prices are the normal purchase price. Game Pass member discounts aren't included.
- Your list is saved in `data/wishlist.json`, and every background check is logged to `data/check.log`.
- The background check is a Windows scheduled task called **"Game Sales Tracker - price check"**.
  To remove it, click **Turn off** in the app.
  If you move this folder, turn background checks off and on again so the task points to the new location.
- Command line: `python app.py --check` runs a check now, and `python app.py --test-toast` shows a sample notification.
- Requires Python 3 and nothing else. It only uses Python's standard library.
