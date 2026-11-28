;;; magit-auto-review-sync.el --- Prepare and publish branch updates -*- lexical-binding: t; -*-

;; SPDX-License-Identifier: GPL-3.0-or-later
;;; Code:
(require 'magit-auto-review)
(require 'diff-mode)
(declare-function magit-auto-review-owner-fetch "magit-auto-review-owner")
(defvar magit-auto-review-owner--process)

(defvar-local magit-auto-review-sync--target nil)
(defvar-local magit-auto-review-sync--status nil)
(defvar-local magit-auto-review-sync--candidate nil)
(defvar-local magit-auto-review-sync--continue nil)
(defvar-local magit-auto-review-sync--process nil)
(defvar-local magit-auto-review-sync--ticket nil)

(defun magit-auto-review-sync--request (command &rest fields)
  (append (list (cons 'command command)) magit-auto-review-sync--target fields))

(defun magit-auto-review-sync--append (line)
  (let ((inhibit-read-only t))
    (save-excursion (goto-char (point-max)) (insert line "\n"))))

(defun magit-auto-review-sync--candidate (value)
  (setq magit-auto-review-sync--candidate value)
  (if (eq t (alist-get 'ready value))
      (magit-auto-review-sync--append
       (format "\nPush target %s · %s\n%s → %s\nBase %s\n%s\n%s\nd inspect diff · p or C-c C-c push and continue · q continue without pushing"
               (alist-get 'remote value) (alist-get 'branch value)
               (alist-get 'original value) (alist-get 'candidate value) (alist-get 'base value)
               (alist-get 'verification value)
               (or (and (not (equal "" (alist-get 'followups value))) (alist-get 'followups value))
                   "No follow-up comment.")))
    (magit-auto-review-sync--append "Review can be retried. r retry · q continue to toolkit")))

(defun magit-auto-review-sync-continue (&optional published)
  (interactive)
  (when (process-live-p magit-auto-review-sync--process)
    (user-error "Sync is running. K cancels it"))
  (let ((next magit-auto-review-sync--continue))
    (setq magit-auto-review-sync--continue nil)
    (quit-window)
    (when next (funcall next))
    (when published
      (cond ((and (derived-mode-p 'magit-auto-review-owner-mode)
                  (not (process-live-p magit-auto-review-owner--process)))
             (magit-auto-review-owner-fetch))
            ((and (derived-mode-p 'magit-auto-review-mode) magit-auto-review--session
                  (not magit-auto-review--editor) (not (process-live-p magit-auto-review--process)))
             (magit-auto-review-refresh))))))

(defun magit-auto-review-sync--choice (prompt choices saved)
  (unless choices (user-error "No eligible Codex model and effort choices for %s" prompt))
  (completing-read prompt choices nil t nil nil (if (member saved choices) saved (car choices))))

(defun magit-auto-review-sync-configure ()
  (interactive)
  (let* ((catalog (alist-get 'models (magit-auto-review--call '((command . "models") (provider . "codex")))))
         (choices (cl-loop for model in catalog append
                           (mapcar (lambda (effort) (concat (alist-get 'value model) ":" effort))
                                   (alist-get 'efforts model))))
         (saved (magit-auto-review--call (magit-auto-review-sync--request "sync-settings")))
         (first (magit-auto-review-sync--choice "First sync reviewer: " choices (car (alist-get 'reviewers saved))))
         (others (seq-remove (lambda (s) (equal (car (split-string first ":")) (car (split-string s ":")))) choices))
         (second (magit-auto-review-sync--choice "Second sync reviewer: " others (cadr (alist-get 'reviewers saved))))
         (fixer (magit-auto-review-sync--choice "Conflict fixer: " (cons "Follow first reviewer" choices)
                                               (alist-get 'fixer saved))))
    (magit-auto-review--call (magit-auto-review-sync--request
                              "sync-configure" (cons 'reviewers (vector first second))
                              (cons 'fixer (unless (equal fixer "Follow first reviewer") fixer))))))

(defun magit-auto-review-sync--run (action)
  (when (process-live-p magit-auto-review-sync--process) (user-error "Sync is running"))
  (let* ((status magit-auto-review-sync--status)
         (foreign (not (eq t (alist-get 'viewerDidAuthor status))))
         (candidate magit-auto-review-sync--candidate))
    (when (and foreign (not (yes-or-no-p
                             (format "%s update for @%s’s branch %s? " (capitalize action)
                                     (alist-get 'login (alist-get 'author status)) (alist-get 'headRefName status)))))
      (user-error "Cancelled"))
    (when (equal action "prepare")
      (let ((settings (magit-auto-review--call (magit-auto-review-sync--request "sync-settings"))))
        (unless (and (= 2 (length (alist-get 'reviewers settings)))
                     (cl-every (lambda (s) (and (stringp s) (not (string-empty-p s)))) (alist-get 'reviewers settings)))
          (magit-auto-review-sync-configure))))
    (magit-auto-review-sync--append (capitalize action))
    (setq magit-auto-review-sync--process
          (magit-auto-review--async
           (magit-auto-review-sync--request (concat "sync-" action) (cons 'force (if foreign t :false))
                                            (cons 'operation (alist-get 'operation candidate))
                                            (cons 'head (alist-get 'headRefOid status))
                                            (cons 'base (alist-get 'baseRefOid status)))
           (lambda (event) (when-let ((line (alist-get 'message event))) (magit-auto-review-sync--append line)))
           (lambda (result)
             (setq magit-auto-review-sync--process nil)
             (if (eq t (alist-get 'published result))
                 (progn (setq magit-auto-review-sync--candidate nil) (magit-auto-review-sync-continue t))
               (magit-auto-review-sync--candidate result)))
           (lambda (err)
             (setq magit-auto-review-sync--process nil)
             (magit-auto-review-sync--append (magit-auto-review--error-message err))
             (when-let ((file (alist-get 'log (nth 3 err)))) (magit-auto-review-sync--append file))
             (when (alist-get 'operation (nth 3 err)) (magit-auto-review-sync--candidate (nth 3 err))))))))

(defun magit-auto-review-sync-prepare ()
  (interactive)
  (unless (and (equal "OPEN" (alist-get 'state magit-auto-review-sync--status))
               (> (or (alist-get 'behind magit-auto-review-sync--status) 0) 0))
    (user-error "No branch update needed"))
  (magit-auto-review-sync--run "prepare"))
(defun magit-auto-review-sync-publish ()
  (interactive)
  (unless (eq t (alist-get 'ready magit-auto-review-sync--candidate)) (user-error "Prepare a candidate first"))
  (magit-auto-review-sync--run "publish"))
(defun magit-auto-review-sync-retry ()
  (interactive)
  (unless (and (alist-get 'operation magit-auto-review-sync--candidate)
               (not (eq t (alist-get 'ready magit-auto-review-sync--candidate))))
    (user-error "No pending review to retry"))
  (magit-auto-review-sync--run "retry"))
(defun magit-auto-review-sync-cancel ()
  (interactive)
  (when (process-live-p magit-auto-review-sync--process) (interrupt-process magit-auto-review-sync--process)))
(defun magit-auto-review-sync-diff ()
  (interactive)
  (unless (eq t (alist-get 'ready magit-auto-review-sync--candidate)) (user-error "No prepared candidate"))
  (let ((default-directory (file-name-as-directory (alist-get 'checkout magit-auto-review-sync--candidate))))
    (magit-diff-range (concat (alist-get 'base magit-auto-review-sync--candidate) ".."
                              (alist-get 'candidate magit-auto-review-sync--candidate)))))

(defvar magit-auto-review-sync-mode-map
  (let ((map (make-sparse-keymap)))
    (set-keymap-parent map special-mode-map)
    (dolist (pair '(("p" . magit-auto-review-sync-publish) ("C-c C-c" . magit-auto-review-sync-publish)
                    ("q" . magit-auto-review-sync-continue) ("s" . magit-auto-review-sync-prepare)
                    ("K" . magit-auto-review-sync-cancel) ("r" . magit-auto-review-sync-retry)
                    ("d" . magit-auto-review-sync-diff) ("m" . magit-auto-review-sync-configure)))
      (define-key map (kbd (car pair)) (cdr pair)))
    map))

(define-derived-mode magit-auto-review-sync-mode special-mode "Branch sync")

;;;###autoload
(defun magit-auto-review-sync-entry (directory repository pr next &optional manual)
  "Check PR before calling NEXT or displaying a prepared update."
  (let* ((target `((cwd . ,directory) (repository . ,repository) (pr . ,pr) (forge . "github")))
         (ticket (setq magit-auto-review-sync--ticket (list repository pr))))
    (magit-auto-review--async
     (cons '(command . "sync-status") target) #'ignore
     (lambda (status)
       (when (eq ticket magit-auto-review-sync--ticket)
         (let* ((saved (alist-get 'retained status))
                (behind (or (alist-get 'behind status) 0))
                (conflict (equal (alist-get 'mergeable status) "CONFLICTING"))
                (offer (and (equal (alist-get 'state status) "OPEN") (or (> behind 0) saved))))
           (if (not (or manual (and offer (y-or-n-p
                                          (cond (saved "Open the retained sync candidate? ")
                                                (conflict (format "PR #%s has merge conflicts with %s (%d behind). Prepare a sync? "
                                                                  pr (alist-get 'baseRefName status) behind))
                                                (t (format "PR #%s is %d commits behind %s. Prepare a sync? "
                                                           pr behind (alist-get 'baseRefName status))))))))
               (funcall next)
             (pop-to-buffer (get-buffer-create (format "*Branch sync %s #%s*" repository pr)))
             (when (process-live-p magit-auto-review-sync--process)
               (setq magit-auto-review-sync--continue next))
             (unless (process-live-p magit-auto-review-sync--process)
               (magit-auto-review-sync-mode)
               (let ((inhibit-read-only t)) (erase-buffer))
               (setq default-directory directory magit-auto-review-sync--target target
                     magit-auto-review-sync--continue next magit-auto-review-sync--status status)
               (magit-auto-review-sync--append (format "%s #%s · %s → %s · %d behind%s\nm models · q continue"
                                                       repository pr (alist-get 'baseRefName status)
                                                       (alist-get 'headRefName status) behind
                                                       (if conflict " · merge conflicts" "")))
               (cond (saved (magit-auto-review-sync--candidate saved))
                     ((and offer (not manual)) (magit-auto-review-sync-prepare))
                     (offer (magit-auto-review-sync--append "s prepare locally"))))))))
     (lambda (err) (when (eq ticket magit-auto-review-sync--ticket)
                     (message "Branch sync check unavailable: %s" (magit-auto-review--error-message err))
                     (funcall next))))))

;;;###autoload
(defun magit-auto-review-branch-sync ()
  (interactive)
  (let ((origin (current-buffer)))
    (magit-auto-review-sync-entry default-directory magit-auto-review--repository magit-auto-review--target
                                  (lambda () (when (buffer-live-p origin) (pop-to-buffer origin))) t)))

(provide 'magit-auto-review-sync)
;;; magit-auto-review-sync.el ends here
