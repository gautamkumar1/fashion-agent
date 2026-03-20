# Support Ticket Testing Guide

This guide will help you test the support ticket feature in the chatbot. Follow these simple steps to see how it works.

---

## What is the Support Ticket Feature?

When the chatbot cannot answer your question properly, it will offer to create a support ticket. This connects you with a real person who can help you better.

---

## How to Test It

### Step 1: Open the Chat

1. Go to the website where the chatbot is available
2. Start a new conversation with the chatbot

### Step 2: Ask a Question the Chatbot Cannot Answer

To trigger the support ticket offer, ask questions that the chatbot doesn't know about. Try these examples:

- "Why can't I access premium features after upgrading?"

### Step 3: Wait for the Support Ticket Offer

The chatbot will respond with something like:

> "I want to make sure I understand — could you explain a bit more? Would you like me to create a support ticket so our team can help?"

This means the chatbot couldn't answer your question confidently.

### Step 4: Say Yes to Create a Ticket

Simply type one of these words:
- yes
- yeah
- sure
- please
- okay
- create ticket
- go ahead

### Step 5: Provide Your Email

The chatbot will ask:

> "Please confirm your email address for this ticket."

Type your email address, for example: `yourname@example.com`

### Step 6: Choose a Category

The chatbot will ask you to pick a category:

> "Under what category should we create this ticket? Choose one: Billing, Technical, Account, Returns, Other."

Just type one of these words:
- Billing
- Technical
- Account
- Returns
- Other

### Step 7: Describe Your Problem (or Use Original Question)

The chatbot will either:
- Use your original question automatically
- Ask you to describe the problem

You can:
- Add more details about your problem
- Type "use summary" if you want to use your original question as is

### Step 8: Confirm the Details

The chatbot will show you a summary like this:

> **Category:** Technical
> 
> **Body:** Why am I not receiving password reset emails?
> 
> Is this correct? Reply Yes or No.

**If everything looks good:** Type "yes"

**If you want to change something:** Type "no", then the chatbot will ask what you want to change:
- Say "category" to change the category only
- Say "body" to change the description only  
- Say "both" to change everything

### Step 9: Ticket Created!

After you confirm, the chatbot will say:

> "Your support ticket has been submitted. Your support ticket #123 has been created."

The number (like #123) is your ticket ID for reference.

---

## Complete Example Conversation

**You:** "Why can't I access premium features after upgrading?"

**Chatbot:** "I want to make sure I understand — could you explain a bit more? Would you like me to create a support ticket so our team can help?"

**You:** "yes"

**Chatbot:** "Please confirm your email address for this ticket."

**You:** "john@example.com"

**Chatbot:** "Under what category should we create this ticket? Choose one: Billing, Technical, Account, Returns, Other."

**You:** "Account"

**Chatbot:** "Category set to **Account**. I'll use your original question as the ticket body. You can add more details now, or reply with 'use summary' to submit as is."

**You:** "I paid yesterday but my account still shows free tier"

**Chatbot:** "**Category:** Account\n\n**Body:** I paid yesterday but my account still shows free tier\n\nIs this correct? Reply Yes or No."

**You:** "yes"

**Chatbot:** "Your support ticket has been submitted. Your support ticket #456 has been created."

---

## Tips for Testing

1. **Try Different Categories:** Test each category (Billing, Technical, Account, Returns, Other) to make sure all work

2. **Test Saying No:** When the chatbot shows the summary, try saying "no" and modifying the category or body

3. **Try Different Ways to Say Yes:** Test with "yeah", "sure", "okay" to make sure all work

4. **Test Invalid Emails:** Try typing something that's not an email to see what happens

5. **Try Random Category Names:** Type something that's not in the list to see if it defaults to "Other"

---

## What Happens After?

- Your ticket is saved in the system with all details
- Support team can see your ticket and will respond
- You can track your ticket using the ticket number
- The support team gets your full conversation history for context

---

## Why This Feature is Useful

- **No Dead Ends:** When the chatbot can't help, you still get support
- **Quick Handoff:** You don't need to explain everything again
- **Better Service:** Real people can help with complex problems
- **Saves Time:** Everything is already documented in the ticket
