#!/usr/bin/python3
"""Docker Lanceur : choisir quels projets Docker tournent."""
import sys
import threading

import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk

import moteur

ID_APP = "local.gpentest.DockerLanceur"


def en_fond(travail, suite):
    """Exécute travail() hors de l'interface, puis suite(resultat, erreur) dedans."""
    def tache():
        try:
            resultat, erreur = travail(), None
        except Exception as e:
            resultat, erreur = None, str(e) or type(e).__name__
        GLib.idle_add(lambda: suite(resultat, erreur) and False)
    threading.Thread(target=tache, daemon=True).start()


def taille(mo):
    return f"{mo / 1024:.1f} Gio".replace(".", ",") if mo >= 1024 else f"{mo:.0f} Mio"


def bouton(icone, bulle, action):
    b = Gtk.Button(icon_name=icone, tooltip_text=bulle, valign=Gtk.Align.CENTER)
    b.add_css_class("flat")
    b.connect("clicked", lambda *_: action())
    return b


class LigneConteneur(Adw.ActionRow):
    def __init__(self, fenetre, c):
        super().__init__(title=GLib.markup_escape_text(c.service))
        self.fenetre, self.c = fenetre, c
        self.web = bouton("web-browser-symbolic", "Ouvrir dans le navigateur", self.ouvrir)
        self.add_suffix(self.web)
        self.add_suffix(bouton("text-x-generic-symbolic", "Voir le journal",
                               lambda: fenetre.voir_journal(self.c)))
        self.inter = Gtk.Switch(valign=Gtk.Align.CENTER, tooltip_text="Démarrer ou arrêter ce conteneur")
        self.signal = self.inter.connect("notify::active", self.basculer)
        self.add_suffix(self.inter)

    def ouvrir(self):
        Gtk.UriLauncher.new(self.c.urls[0]).launch(self.fenetre, None, None)

    def basculer(self, *_):
        marche, c = self.inter.get_active(), self.c
        self.fenetre.agir(c.projet, lambda: moteur.basculer_conteneur(c, marche))

    def actualiser(self, c, mem, occupe):
        self.c = c
        texte = c.description + (f" · {taille(mem[c.id])}" if c.actif and mem.get(c.id) else "")
        self.set_subtitle(GLib.markup_escape_text(texte))
        (self.add_css_class if c.en_panne else self.remove_css_class)("error")
        self.web.set_visible(bool(c.urls) and c.etat == "running")
        self.inter.set_sensitive(not occupe)
        if not occupe:
            self.inter.handler_block(self.signal)
            self.inter.set_active(c.actif)
            self.inter.handler_unblock(self.signal)


class LigneProjet(Adw.ExpanderRow):
    def __init__(self, fenetre, p):
        super().__init__(title=GLib.markup_escape_text(p.nom))
        self.fenetre, self.p = fenetre, p
        self.attente = Gtk.Spinner(valign=Gtk.Align.CENTER)
        self.demarrer = Gtk.Button(label="Démarrer", valign=Gtk.Align.CENTER)
        self.demarrer.add_css_class("suggested-action")
        self.demarrer.connect("clicked", lambda *_: fenetre.agir(
            self.p.nom, lambda p=self.p: moteur.demarrer_projet(p)))
        self.arreter = Gtk.Button(label="Arrêter", valign=Gtk.Align.CENTER)
        self.arreter.connect("clicked", lambda *_: fenetre.agir(
            self.p.nom, lambda p=self.p: moteur.arreter_projet(p)))
        for w in (self.attente, self.demarrer, self.arreter):
            self.add_suffix(w)
        self.auto = Adw.SwitchRow(title="Démarrage auto",
                                  subtitle="Relancé à l'allumage du PC, sauf si vous l'avez arrêté")
        self.signal = self.auto.connect("notify::active", self.regler_auto)
        self.add_row(self.auto)
        self.lignes = {}
        for c in p.conteneurs:
            self.lignes[c.id] = LigneConteneur(fenetre, c)
            self.add_row(self.lignes[c.id])

    def regler_auto(self, *_):
        actif, p = self.auto.get_active(), self.p
        self.fenetre.agir(p.nom, lambda: moteur.regler_demarrage_auto(p, actif))

    def actualiser(self, p, mem, occupe):
        self.p = p
        n, total = p.nb_actifs, len(p.permanents)
        texte = "Arrêté" if not p.un_actif else "En marche" if p.complet else f"{n} sur {total} en marche"
        ram = sum(mem.get(c.id, 0) for c in p.conteneurs if c.actif)
        if ram:
            texte += f" · {taille(ram)}"
        if p.en_panne:
            texte += " · problème détecté"
        self.set_subtitle("Opération en cours…" if occupe else texte)
        self.attente.set_visible(occupe)
        self.attente.set_spinning(occupe)
        self.demarrer.set_visible(not p.complet and not occupe)
        self.arreter.set_visible(p.un_actif and not occupe)
        self.auto.set_sensitive(not occupe)
        if not occupe:
            self.auto.handler_block(self.signal)
            self.auto.set_active(p.demarrage_auto)
            self.auto.handler_unblock(self.signal)
        for c in p.conteneurs:
            self.lignes[c.id].actualiser(c, mem, occupe)


class Fenetre(Adw.ApplicationWindow):
    def __init__(self, app):
        super().__init__(application=app, title="Docker Lanceur", default_width=680, default_height=720)
        self.projets, self.lignes, self.mem = [], {}, {}
        self.occupes, self.structure = set(), None
        self.lecture = self.mesure = False
        self.version = 0  # écarte une lecture commencée avant la fin d'une action

        self.titre = Adw.WindowTitle(title="Docker Lanceur", subtitle="Chargement…")
        entete = Adw.HeaderBar(title_widget=self.titre)
        entete.pack_start(bouton("view-refresh-symbolic", "Actualiser", self.tout_lire))
        self.tout = Gtk.Button(label="Tout arrêter")
        self.tout.connect("clicked", self.confirmer_tout)
        entete.pack_end(self.tout)
        self.pile = Gtk.Stack()
        self.page = Adw.PreferencesPage()
        self.groupe = None
        self.vide = Adw.StatusPage(icon_name="dialog-information-symbolic", title="Chargement…")
        self.pile.add_named(self.vide, "vide")
        self.pile.add_named(self.page, "liste")
        vue = Adw.ToolbarView(content=self.pile)
        vue.add_top_bar(entete)
        self.set_content(vue)

        self.connect("notify::is-active", lambda *_: self.is_active() and self.tout_lire())
        # Rien n'est interrogé quand la fenêtre est en arrière-plan.
        GLib.timeout_add_seconds(4, self.periodique, self.lire)
        GLib.timeout_add_seconds(15, self.periodique, self.mesurer)
        self.tout_lire()

    def periodique(self, f):
        if self.is_active():
            f()
        return True

    def tout_lire(self):
        self.lire()
        self.mesurer()

    def lire(self):
        if self.lecture:
            return
        self.lecture, version = True, self.version

        def suite(projets, erreur):
            self.lecture = False
            if version != self.version:
                self.lire()
            elif erreur:
                self.message("Docker ne répond pas", erreur)
            else:
                self.projets = projets
                self.afficher()
        en_fond(moteur.lister, suite)

    def mesurer(self):
        if self.mesure:
            return
        self.mesure = True

        def suite(mem, erreur):
            self.mesure = False
            if not erreur:
                self.mem = mem
                if self.lignes:
                    self.afficher()
        en_fond(moteur.memoire, suite)

    def message(self, titre, texte):
        self.vide.set_title(titre)
        self.vide.set_description(GLib.markup_escape_text(texte))
        self.pile.set_visible_child_name("vide")
        self.titre.set_subtitle("")
        self.tout.set_sensitive(False)

    def afficher(self):
        if not self.projets:
            self.message("Aucun conteneur", "Créez un projet avec « docker compose up -d » : il apparaîtra ici.")
            return
        structure = [(p.nom, [c.id for c in p.conteneurs]) for p in self.projets]
        if structure != self.structure:
            ouverts = {n for n, l in self.lignes.items() if l.get_expanded()}
            if self.groupe:
                self.page.remove(self.groupe)
            self.groupe = Adw.PreferencesGroup()
            self.lignes = {}
            for p in self.projets:
                ligne = self.lignes[p.nom] = LigneProjet(self, p)
                ligne.set_expanded(p.nom in ouverts)
                self.groupe.add(ligne)
            self.page.add(self.groupe)
            self.structure = structure
        for p in self.projets:
            self.lignes[p.nom].actualiser(p, self.mem, p.nom in self.occupes)
        actifs = [c for p in self.projets for c in p.conteneurs if c.actif]
        ram = sum(self.mem.get(c.id, 0) for c in actifs)
        s = "s" if len(actifs) > 1 else ""
        self.titre.set_subtitle(f"{len(actifs)} conteneur{s} en marche" + (f" · {taille(ram)} de RAM" if ram else ""))
        self.tout.set_sensitive(bool(actifs) and not self.occupes)
        self.pile.set_visible_child_name("liste")

    def agir(self, nom, travail):
        if nom in self.occupes:
            return
        self.occupes.add(nom)
        self.afficher()

        def suite(_, erreur):
            self.occupes.discard(nom)
            self.version += 1
            self.tout_lire()
            if erreur:
                self.alerte(f"Problème avec {nom}", erreur)
        en_fond(travail, suite)

    def alerte(self, titre, texte):
        d = Adw.AlertDialog(heading=titre, body=texte)
        d.add_response("ok", "Fermer")
        d.present(self)

    def confirmer_tout(self, *_):
        d = Adw.AlertDialog(heading="Arrêter tous les conteneurs ?",
                            body="Vos données sont conservées. Vous pourrez relancer chaque projet ici.")
        d.add_response("non", "Annuler")
        d.add_response("oui", "Tout arrêter")
        d.set_response_appearance("oui", Adw.ResponseAppearance.DESTRUCTIVE)
        d.set_close_response("non")

        def reponse(_, r):
            if r == "oui":
                for p in self.projets:
                    if p.un_actif:
                        self.agir(p.nom, lambda p=p: moteur.arreter_projet(p))
        d.connect("response", reponse)
        d.present(self)

    def voir_journal(self, c):
        def suite(texte, erreur):
            vue = Gtk.TextView(editable=False, monospace=True, wrap_mode=Gtk.WrapMode.WORD_CHAR,
                               left_margin=12, right_margin=12, top_margin=12, bottom_margin=12)
            vue.get_buffer().set_text(erreur or texte)
            barre = Adw.ToolbarView(content=Gtk.ScrolledWindow(child=vue, vexpand=True))
            barre.add_top_bar(Adw.HeaderBar())
            Adw.Dialog(title=f"Journal : {c.nom}", child=barre,
                       content_width=800, content_height=560).present(self)
            fin = vue.get_buffer().create_mark(None, vue.get_buffer().get_end_iter(), False)
            # Deux passages : GTK ne connaît la hauteur exacte du texte qu'après affichage.
            for delai in (150, 600):
                GLib.timeout_add(delai, lambda: vue.scroll_to_mark(fin, 0, True, 0, 1) and False)
        en_fond(lambda: moteur.journal(c), suite)


class Application(Adw.Application):
    def __init__(self):
        super().__init__(application_id=ID_APP, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)

    def do_activate(self):
        (self.get_active_window() or Fenetre(self)).present()


if __name__ == "__main__":
    GLib.set_prgname(ID_APP)
    sys.exit(Application().run(sys.argv))
