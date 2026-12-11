export const PAYMENT_METHOD_OPTIONS = [
  {
    key: 'UPI',
    label: 'UPI',
    description: 'Google Pay, PhonePe, Paytm, BHIM',
    gateway: 'razorpay',
    submethods: ['Google Pay', 'PhonePe', 'Paytm', 'BHIM'],
  },
  {
    key: 'Card',
    label: 'Credit / Debit Card',
    description: 'Visa, Mastercard, RuPay via Razorpay',
    gateway: 'razorpay',
    submethods: ['Visa', 'Mastercard', 'RuPay'],
  },
  {
    key: 'Net Banking',
    label: 'Net Banking',
    description: 'Major Indian banks via Razorpay',
    gateway: 'razorpay',
    submethods: ['HDFC Bank', 'ICICI Bank', 'State Bank of India', 'Axis Bank', 'Kotak Mahindra Bank', 'Other Bank'],
  },
  {
    key: 'Cash on Delivery',
    label: 'Cash on Delivery',
    description: 'Pay in cash when order is delivered',
    gateway: 'offline',
    submethods: ['Cash on Delivery'],
  },
  {
    key: 'Pay at Restaurant',
    label: 'Pay at Restaurant',
    description: 'Settle at counter via Cash, UPI or Card',
    gateway: 'hybrid',
    submethods: ['Cash', 'UPI', 'Card'],
  },
];

export const PAYMENT_STATUS_LIST = ['Pending', 'Success', 'Failed', 'Cancelled', 'Partially Refunded', 'Refunded'];

export function isOnlineGatewayPayment(method, submethod) {
  if (['UPI', 'Card', 'Net Banking'].includes(method)) return true;
  if (method === 'Pay at Restaurant' && ['UPI', 'Card'].includes(submethod)) return true;
  return false;
}
