# Récup

Petit site perso qui tourne sur ton PC. Tu colles un lien (ou tu tapes un pseudo Snap), il détecte le réseau et t'affiche les médias à télécharger.

| Ce que tu colles | Ce que tu récupères |
|---|---|
| Lien d'une vidéo TikTok (`/video/`, `vm.tiktok.com/...`) | La vidéo sans filigrane, meilleure résolution dispo |
| Lien d'un post photo TikTok (`/photo/`) | Toutes les images + le son |
| Lien d'une story TikTok | La vidéo ou les images de la story (voir limites) |
| Pseudo Snapchat (`djsnake`, `@djsnake`) ou lien `snapchat.com/add/...` | La story publique en cours + les stories à la une + les derniers Spotlight |
| Lien `snapchat.com/spotlight/...` | La vidéo Spotlight |
| Lien d'une publication X / Twitter (`/status/...`) | Photos en qualité d'origine (`name=orig`) et vidéos au meilleur débit |
| Lien de profil Instagram (`instagram.com/pseudo`) | Stories en cours, stories à la une, publications, reels (onglets, « Charger plus ») |
| Lien Instagram de publication, reel, story, story à la une (`/stories/highlights/…`, `/s/…`) | Le ou les médias en qualité d'origine |

## Noms des fichiers

Chaque fichier est nommé `pseudo_reseau_identifiant.extension`, par exemple :

```
khaby.lame_tiktok_7234567890123456789.mp4
demo_x_1859000000000000000_01.jpg        (plusieurs médias dans la même publication -> _01, _02…)
autre_compte_x_1777000000000000000.jpg   (média d'une publication citée : pseudo et id de celle-ci)
djsnake_snapchat_W7snap1AbC.mp4          (Snapchat : un identifiant par snap)
```

Le zip « Tout télécharger » suit la même règle, et les fichiers à l'intérieur gardent ces noms.

## Sur le téléphone

- Touche un aperçu pour l'ouvrir en grand. Glisse à gauche ou à droite pour passer au média suivant, vers le bas pour fermer. Le bouton retour du téléphone ferme aussi l'aperçu.
- Le bouton **Télécharger** lance le téléchargement du fichier affiché.
- Sur PC : flèches gauche et droite pour naviguer, Échap pour fermer.

## Lancer

1. Il faut Python 3.10 ou plus récent. S'il n'est pas installé : `winget install Python.Python.3.12`.
2. Conseillé : ffmpeg, pour assembler image et son en qualité max : `winget install Gyan.FFmpeg`.
3. Double-clique sur **`lancer.bat`**. Au premier lancement il installe tout ce qu'il faut (environ une minute), puis il ouvre le site dans ton navigateur.

À chaque lancement, `yt-dlp` et `gallery-dl` sont mis à jour. C'est voulu : TikTok, X et Instagram changent souvent leur code, et ces outils suivent.

### Depuis ton téléphone

La fenêtre affiche une adresse du type `http://192.168.1.23:8000`. Ouvre-la sur ton téléphone, connecté au même Wi-Fi. La première fois, Windows te demande si Python peut accéder au réseau : réponds **Autoriser (réseaux privés)**.

Astuce iPhone : dans Safari, *Partager → Sur l'écran d'accueil* pour l'avoir comme une appli.

## Connecter ton compte Instagram secondaire

> **Déjà fait dans ta version** : le `sessionid` de ton compte secondaire est dans le fichier `.env` à la racine (ligne `IG_SESSIONID=`). Ce fichier est ignoré par git : il ne part jamais sur GitHub. Le site démarre donc déjà connecté. Les étapes ci-dessous servent seulement si la session expire un jour : colle alors un nouveau `sessionid` via le bouton **Compte Instagram**, il prend le dessus sur celui du code.
>
> Ne partage pas le fichier `.env` ni le dossier `cookies/` : ils donnent accès au compte. Sur un nouveau PC, copie `.env.example` en `.env` et remplis la valeur.

Instagram ne montre presque rien sans compte : les profils, les stories et les stories à la une passent par la session de ton compte secondaire. Récup fait alors les mêmes requêtes que le site instagram.com quand tu y es connecté.

1. Sur ton PC, ouvre **instagram.com** dans Chrome et connecte-toi avec le compte secondaire.
2. Appuie sur **F12**, puis onglet **Application**, puis **Cookies** › `https://www.instagram.com`.
3. Copie la **valeur** de la ligne `sessionid`.
4. Dans Récup, clique sur **Compte Instagram** (en haut à droite), colle la valeur, puis **Connecter**.

Ensuite, **ne clique pas sur « Se déconnecter »** dans Instagram, ça couperait aussi la session dans Récup. Ferme simplement l'onglet.

La session est enregistrée uniquement sur ton PC (`cookies/instagram_session.json`). Elle donne accès au compte : ne partage pas ce fichier.

### Pour que ça tienne dans la durée

- Utilise un compte secondaire qui a l'air normal : photo de profil, quelques abonnements, utilisé de temps en temps depuis ton téléphone ou ton PC.
- Récup fait une seule requête à la fois avec une pause entre chaque, et ne charge un onglet que quand tu l'ouvres. Évite quand même d'enchaîner des dizaines de profils d'affilée.
- Si Instagram demande une vérification, ou si la session expire, Récup l'affiche. Ouvre alors le compte dans le navigateur, valide, puis recolle le `sessionid`.
- Si Instagram dit de ralentir, attends 10 à 15 minutes.
- Pour un compte privé, le compte secondaire doit y être abonné.

## Cookies pour les autres réseaux (en secours)

Pour TikTok ou X, si un contenu demande d'être connecté, tu peux exporter les cookies avec l'extension **Get cookies.txt LOCALLY**, puis les mettre dans `cookies/tiktok.txt` ou `cookies/twitter.txt`.

## Mettre en ligne (Vercel)

1. Dans ton projet sur vercel.com, ouvre **Settings › Environment Variables** et ajoute :
   - `APP_PASSWORD` : le mot de passe qui protège le site (obligatoire en ligne, sinon n'importe qui peut utiliser ton compte Instagram) ;
   - `IG_SESSIONID` : la valeur du cookie `sessionid` de ton compte secondaire.
2. Onglet **Deployments**, sur le dernier déploiement : **⋯ › Redeploy** (les variables ne sont prises en compte qu'après un nouveau déploiement).

Limites propres à Vercel : une réponse ne peut pas dépasser 4,5 Mo (certaines grosses vidéos peuvent échouer), le « Charger plus » d'un profil peut parfois demander de relancer la recherche, et TikTok et Instagram bloquent plus souvent les serveurs que ta connexion de chez toi.

## Limites à connaître

- **Snapchat** : seuls les comptes publics (créateurs, profils publics) ont une story accessible. Les stories réservées aux amis ne sont jamais récupérables, et c'est normal.
- **Stories TikTok** : elles disparaissent après 24 h. Certaines demandent d'être connecté (dans ce cas, ajoute `cookies/tiktok.txt`).
- **X** : les publications de comptes privés ou marquées « sensibles » peuvent nécessiter `cookies/twitter.txt`.
- **Instagram** : sans compte connecté, seules les publications et les reels passent, et pas toujours. Les liens de profil et de story demandent le compte secondaire.
- Les fichiers sont gardés dans `telechargements_temp/` pendant 1 h maximum, puis effacés. Ils sont aussi effacés quand tu fermes le site.

Usage perso uniquement : republier le contenu des autres va contre les conditions des plateformes et le droit d'auteur.

## Dépannage

| Problème | Solution |
|---|---|
| « yt-dlp : Unable to extract… » | La plateforme a changé son code. Relance `lancer.bat` (ça met yt-dlp à jour). Si ça persiste, attends un jour ou deux qu'un correctif sorte. |
| Vidéo TikTok qui ne se lit pas sur le PC | Installe ffmpeg, ou ouvre-la avec VLC. |
| Le téléphone n'arrive pas à ouvrir le site | Vérifie le même Wi-Fi, et le pare-feu Windows (autoriser Python sur les réseaux privés). |
| Port 8000 déjà utilisé | Dans `lancer.bat`, ajoute `set PORT=8080` avant la ligne `run.py`. |

## Structure

```
lancer.bat            installe et démarre
run.py                démarre le serveur (port 8000)
app/detect.py         reconnaît le réseau et le type de lien
app/platforms/        un fichier par réseau (tiktok, snapchat, twitter, instagram)
app/common.py         téléchargements, yt-dlp, gallery-dl, nettoyage
app/server.py         API + fichiers
static/index.html     l'interface
```
