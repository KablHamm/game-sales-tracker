# Wishlist

Wishlist tracks your games on **Steam, GOG and Xbox / Microsoft Store**. It shows a **Windows notification**
when a game drops to the price you set or below.

## Using it

1. Open **Wishlist** from your desktop or Start menu (or double-click **`Wishlist.bat`**).
   It opens in your browser at http://localhost:8765. Click **Quit** on the page to close it.
2. **Steam:** paste your profile link under *Import your Steam wishlist*. Your profile's *Game details*
   must be set to Public. Run the import again any time to pick up newly wishlisted games.
3. **GOG / Xbox:** these stores only show wishlists when you're signed in, so add those games with the search box.
   Type a name or paste the game's store link.
4. Enter a target price on each game ("Alert me at or below"). Games with no target never alert.
5. Leave **Background checks** on. Windows then checks prices every few hours (and a few minutes after you log in),
   even when the Wishlist page is closed.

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

## Phone web app (no extra app needed)

Open **https://kablhamm.github.io/game-sales-tracker/** in Chrome on your phone (or scan the QR code in the PC app's GitHub section).

1. Tap **⋮** > **Add to Home screen** (or **Install app**) so it opens like an app.
2. Tap **Connect** and follow the steps to make a GitHub key that can only change this one repository.
   The key stays on your phone.
3. Tap **Turn on notifications**, then **Send a test**.

From the phone you can see prices, change targets, remove games, and add games by pasting a Steam, GOG or Xbox
store link. The full name search and Steam wishlist import are on the PC app.
Notifications are sent by the GitHub price check, so they arrive even when your PC is off.

The repository is **public** (free GitHub Pages needs that), so anyone could see which games you're watching and your targets.
No passwords, keys or personal details are stored in it.

## What else it does

- **Cheaper elsewhere:** each game is looked up on Steam, GOG and Xbox (console versions), and the cheapest store is shown.
  Alerts fire when *any* store hits your target.
- **Targets as a price or a percentage:** "£10 or less" or "60% off or more". Settings has **Set targets for lots of games**:
  give every game without a target a % off, or use each game's best-ever discount.
- **Is it a good deal?** Badges for **🏆 All-time low** and **📉 Lowest we've seen**, a "Best ever: N% off" line
  (from CheapShark), and a small price-history graph once a price has changed.
- **Game Pass:** games included with Xbox / PC Game Pass or EA Play get a 🟩 badge and a filter, so you don't buy them by mistake.
- **Summary notification:** every morning (or Mondays, or off): "12 of your games are on sale, 2 at your price…".
- **Free games:** an alert and a list when a game is free to keep on Steam, Epic or GOG (from GamerPower).
- **Release alerts:** when an unreleased game on your list comes out or opens for pre-order.
- **Bought:** mark games ✓ Bought to stop their alerts. Games imported from a wishlist that later disappear from it
  (usually because you bought them) move to Bought automatically, and move back if they reappear.

## Running on GitHub (alerts when your PC is off)

This copy runs in the repository **KablHamm/game-sales-tracker**.
GitHub Actions checks prices on schedule and sends notifications to phones that turned them on in the web app.

- **Changes upload automatically.** Edit games and targets in the app as usual, and they're uploaded to GitHub straight away.
  Opening the app downloads the latest prices the cloud found.
- **Cloud alerts go to your phone.** GitHub can't show Windows pop-ups, and the Windows background task
  was removed so you don't get duplicate checks.
  For alerts on this PC too, open the web app in Chrome or Edge here and turn on notifications.
- **Run cloud check now** in the app (or the *Actions* tab on GitHub) starts a check straight away.
- **The key that signs notifications** is an encrypted repository secret named `VAPID_PRIVATE_KEY`.
  (Optional ntfy alerts use a secret named `NTFY_TOPIC`, which is off.)
- **If you change the app's code**, click *Upload code changes* (or run `python app.py --publish`).
- **To stop cloud checks**, go to the repo on GitHub, then *Actions* > *Price check* > *Disable workflow*, or delete the repository.
- **Cost:** it's free. Actions minutes are unlimited for public repositories.
- **Setting it up again elsewhere:** `python app.py --cloud-setup <repo-name>` (needs the GitHub CLI, signed in with `gh auth login`).

## Details

- Prices use the region set at the top of the page (UK / £ by default).
- Xbox prices are the normal purchase price. Game Pass member discounts aren't included.
- Your list is saved in `data/wishlist.json`, and every background check is logged to `data/check.log`.
- The background check is a Windows scheduled task called **"Wishlist - price check"**.
  To remove it, click **Turn off** in the app.
  If you move this folder, turn background checks off and on again so the task points to the new location.
- Command line: `python app.py --check` runs a check now, and `python app.py --test-toast` shows a sample notification.
- Requires Python 3 and nothing else. It only uses Python's standard library.
