import React, { useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { ArrowLeft, Check, Loader2, LogOut, Trash2 } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { toast } from '@/hooks/use-toast';
import { updateUserProfile } from '@/api/auth';
import { readToken } from '@/lib/api';
import { errorMessage } from '@/lib/errors';
import { ApiError } from '@/lib/authErrors';
import { clearSession, deleteAccount, displayName, initials, renewSession } from '@/lib/session';
import { readStoredUser } from '@/lib/storedUser';

const Profile = () => {
  const navigate = useNavigate();
  const [user, setUser] = useState(() => readStoredUser());
  const [email, setEmail] = useState(user?.email || '');
  const [contactName, setContactName] = useState(user?.emergency_contact?.name || '');
  const [contactEmail, setContactEmail] = useState(user?.emergency_contact?.email || '');
  const [isSaving, setIsSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [confirmingDelete, setConfirmingDelete] = useState(false);
  const [deletePassword, setDeletePassword] = useState('');
  const [isDeleting, setIsDeleting] = useState(false);

  // Check the sign in and load the saved account, so the form never shows
  // details that are out of date or lets someone edit after it ran out.
  useEffect(() => {
    const token = readToken();
    if (!token) {
      navigate('/login', { replace: true });
      return;
    }
    let active = true;
    renewSession(token)
      .then((profile) => {
        if (!active) return;
        if (!profile) {
          navigate('/login', { replace: true });
          return;
        }
        setUser(profile);
        setEmail(profile.email || '');
        setContactName(profile.emergency_contact?.name || '');
        setContactEmail(profile.emergency_contact?.email || '');
      })
      .catch(() => {
        // Offline. Keep the cached account.
      });
    return () => {
      active = false;
    };
  }, [navigate]);

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    setIsSaving(true);
    setSaved(false);
    try {
      const updated = await updateUserProfile(user, email.trim(), contactName.trim(), contactEmail.trim());
      setUser(updated);
      setSaved(true);
      toast({ title: 'Profile saved', description: 'Reports will alert your emergency contact.' });
    } catch (error) {
      if (error instanceof ApiError && error.status === 401) {
        clearSession();
        toast({ variant: 'destructive', title: 'Sign in again', description: 'Your sign in ran out, so the changes were not saved.' });
        navigate('/login');
        return;
      }
      const message = errorMessage(error, 'Failed to update profile');
      toast({
        variant: 'destructive',
        title: 'Not saved',
        description: message === 'Failed to fetch' ? 'Cannot reach SafeStride right now.' : message,
      });
    } finally {
      setIsSaving(false);
    }
  };

  const handleDelete = async (e: React.FormEvent) => {
    e.preventDefault();
    const token = readToken();
    if (!token) {
      navigate('/login');
      return;
    }
    setIsDeleting(true);
    try {
      const reports = await deleteAccount(token, deletePassword);
      toast({
        title: 'Account deleted',
        description: reports === 1 ? 'Your account and your 1 report are gone.' : `Your account and your ${reports} reports are gone.`,
      });
      navigate('/login', { replace: true });
    } catch (error) {
      const message = errorMessage(error, 'Could not delete the account');
      toast({
        variant: 'destructive',
        title: 'Not deleted',
        description: message === 'Failed to fetch' ? 'Cannot reach SafeStride right now.' : message,
      });
      // A sign in that ran out cannot be fixed with the password here.
      if (error instanceof ApiError && error.status === 401 && message !== 'Wrong password') {
        clearSession();
        navigate('/login');
      }
    } finally {
      setIsDeleting(false);
    }
  };

  return (
    <main className="min-h-[100dvh] bg-background pt-safe">
      <header className="sticky top-0 z-10 border-b border-border/70 bg-background/95 md:bg-background/80 md:backdrop-blur-xl">
        <div className="mx-auto flex h-16 max-w-xl items-center gap-2 px-3">
          <Button asChild variant="ghost" size="icon" aria-label="Back to the map">
            <Link to="/home"><ArrowLeft className="h-5 w-5" /></Link>
          </Button>
          <h1 className="text-[17px] font-semibold">Profile</h1>
        </div>
      </header>

      <div className="mx-auto max-w-xl px-4 pb-16 pt-8 animate-fade-up">
        <div className="mb-8 flex items-center gap-4">
          <span className="grid h-16 w-16 shrink-0 place-items-center rounded-full bg-foreground text-[20px] font-semibold text-background">
            {initials(user)}
          </span>
          <div className="min-w-0">
            <p className="truncate text-[20px] font-semibold tracking-tight">{displayName(user) || 'Your account'}</p>
            <p className="truncate text-[14px] text-muted-foreground">{user?.email}</p>
          </div>
        </div>

        <form onSubmit={handleSubmit} className="space-y-6">
          <Section title="Account">
            <Field label="Email" htmlFor="email">
              <Input id="email" type="email" autoComplete="email" value={email} onChange={(e) => { setEmail(e.target.value); setSaved(false); }} required />
            </Field>
          </Section>

          <Section title="Emergency contact" note="This person gets an email with your location and what you said whenever you file a report.">
            <Field label="Name" htmlFor="contactName">
              <Input id="contactName" value={contactName} onChange={(e) => { setContactName(e.target.value); setSaved(false); }} required />
            </Field>
            <Field label="Email" htmlFor="contactEmail">
              <Input id="contactEmail" type="email" value={contactEmail} onChange={(e) => { setContactEmail(e.target.value); setSaved(false); }} required />
            </Field>
          </Section>

          <Button type="submit" size="lg" className="w-full" disabled={isSaving}>
            {isSaving ? <Loader2 className="animate-spin" /> : saved ? <Check /> : null}
            {isSaving ? 'Saving' : saved ? 'Saved' : 'Save changes'}
          </Button>
        </form>

        <Button
          variant="ghost"
          size="lg"
          className="mt-3 w-full text-muted-foreground"
          onClick={() => { clearSession(); navigate('/login'); }}
        >
          <LogOut /> Sign out
        </Button>

        <section className="mt-10 space-y-4 rounded-[24px] border border-destructive/40 p-5">
          <div>
            <h2 className="text-[15px] font-semibold">Delete account</h2>
            <p className="mt-1 text-[13px] leading-snug text-muted-foreground">
              This deletes your account, your emergency contact and every report you filed, and it cannot be undone.
            </p>
          </div>
          {confirmingDelete ? (
            <form onSubmit={handleDelete} className="space-y-4">
              <Field label="Password" htmlFor="deletePassword">
                <Input
                  id="deletePassword"
                  type="password"
                  autoComplete="current-password"
                  value={deletePassword}
                  onChange={(e) => setDeletePassword(e.target.value)}
                  required
                />
              </Field>
              <div className="flex gap-3">
                <Button
                  type="button"
                  variant="outline"
                  className="flex-1"
                  onClick={() => { setConfirmingDelete(false); setDeletePassword(''); }}
                  disabled={isDeleting}
                >
                  Cancel
                </Button>
                <Button type="submit" variant="destructive" className="flex-1" disabled={isDeleting || !deletePassword}>
                  {isDeleting ? <Loader2 className="animate-spin" /> : <Trash2 />}
                  {isDeleting ? 'Deleting' : 'Delete for good'}
                </Button>
              </div>
            </form>
          ) : (
            <Button variant="outline" className="w-full text-destructive" onClick={() => setConfirmingDelete(true)}>
              <Trash2 /> Delete account
            </Button>
          )}
        </section>
      </div>
    </main>
  );
};

const Section = ({ title, note, children }: { title: string; note?: string; children: React.ReactNode }) => (
  <section className="space-y-4 rounded-[24px] border border-border/70 p-5">
    <div>
      <h2 className="text-[15px] font-semibold">{title}</h2>
      {note && <p className="mt-1 text-[13px] leading-snug text-muted-foreground">{note}</p>}
    </div>
    {children}
  </section>
);

const Field = ({ label, htmlFor, children }: { label: string; htmlFor: string; children: React.ReactNode }) => (
  <div className="space-y-1.5">
    <label htmlFor={htmlFor} className="block px-1 text-[13px] font-medium">{label}</label>
    {children}
  </div>
);

export default Profile;
